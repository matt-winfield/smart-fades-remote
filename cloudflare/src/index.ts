import { Container } from "@cloudflare/containers";
import workerInfo from "./worker-info.generated.json";

// Starting a cold container can fail for a while (no capacity yet, an instance from the
// previous deploy still counted), so an analysis is retried this many times, this far apart.
const START_ATTEMPTS = 8;
const START_RETRY_MS = 5_000;

interface Env {
  ANALYZER: DurableObjectNamespace<Analyzer>;
  SFR_TOKEN: string;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (pathname === "/healthz") {
      return json(200, { ok: true });
    }
    if (!env.SFR_TOKEN) {
      return json(500, { error: "this worker has no SFR_TOKEN secret" });
    }
    if (!(await tokenMatches(request, env.SFR_TOKEN))) {
      return json(401, { error: "invalid token" });
    }
    if (request.method === "GET" && pathname === "/v1/info") {
      // answered here, so checking the worker never wakes (and bills) a container
      return json(200, { ...workerInfo, ready: true, served_by: "cloudflare-worker" });
    }
    if (request.method === "POST" && pathname === "/v1/analyze") {
      return analyze(request, env);
    }
    return json(404, { error: "not found" });
  },
};

/** The analysis worker image (worker/Dockerfile), started on demand and stopped when idle. */
export class Analyzer extends Container<Env> {
  defaultPort = 8080;
  // Stop soon after each analysis: the instance is billed for as long as it runs, and tracks
  // arrive minutes apart. A request in flight keeps it awake, however long it takes.
  sleepAfter = "30s";
  // the models are baked into the image, so the container needs no internet access
  enableInternet = false;
  // only this Worker can reach the container, and it checks the token first
  envVars = { SFR_ALLOW_NO_TOKEN: "1" };
}

async function analyze(request: Request, env: Env): Promise<Response> {
  // one named instance, so consecutive tracks reuse a warm container; it analyses one
  // track at a time and the plugin sends at most two at once
  const container = env.ANALYZER.getByName("analyzer");
  // held in memory so the upload can be replayed; a track is a few MB of FLAC
  const body = await request.arrayBuffer();
  let lastError = "";
  for (let attempt = 1; attempt <= START_ATTEMPTS; attempt++) {
    try {
      const response = await container.fetch(new Request(request, { method: "POST", body }));
      // the analysis server always answers JSON; a plain-text server error comes from the
      // container platform (no capacity yet, still starting, instance limit during a rollout)
      const fromPlatform =
        response.status >= 500 &&
        !(response.headers.get("content-type") ?? "").includes("application/json");
      if (!fromPlatform) {
        return response;
      }
      lastError = (await response.text()).slice(0, 200);
    } catch (error) {
      lastError = String(error);
    }
    console.warn(`analysis container attempt ${attempt} failed: ${lastError}`);
    await new Promise((resolve) => setTimeout(resolve, START_RETRY_MS));
  }
  return json(503, { error: `analysis container unavailable: ${lastError}` });
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

async function tokenMatches(request: Request, expected: string): Promise<boolean> {
  const supplied = (request.headers.get("Authorization") ?? "").replace(/^Bearer /, "");
  // compare digests so the comparison takes the same time whatever the input
  const [a, b] = await Promise.all([digest(supplied), digest(expected)]);
  return crypto.subtle.timingSafeEqual(a, b);
}

async function digest(value: string): Promise<ArrayBuffer> {
  return crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
}
