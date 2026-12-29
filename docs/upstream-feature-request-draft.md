<!--
Draft only. Under the Open Home Foundation AI policy, post this yourself, in your own words,
after checking every claim. Don't let a tool post it. Feature requests go in
https://github.com/music-assistant/support/discussions/new?category=feature-requests-and-ideas.
Keep it short; maintainers asked for the minimum needed to get the intent across.
-->

# Smart Fades: option to run the analysis on another machine

**What:** an option in the Smart Fades provider to send the analysis to a remote worker, not run it locally. The default stays local and behaves exactly as it does today.

**Why:** the analysis has hardware requirements that many Music Assistant hosts don't meet: AVX2 on x86, which rules out the Celeron and Atom CPUs in a lot of NAS boxes, and at least 4 GB of RAM (6 GB recommended). A 4 GB Raspberry Pi passes the check, but the provider's own warning says hosts near the minimum may run out of memory, and on a Pi that also runs Home Assistant the analysis competes with playback for CPU and memory. Playback on those machines is fine; only the analysis is too heavy. The earlier threads show how many people this affects, and why a slow software fallback was ruled out:
- https://github.com/orgs/music-assistant/discussions/5686
- https://github.com/music-assistant/support/issues/5673

**What I've tried:** I run a fork of the Smart Fades provider with these changes:
- A "processing mode" setting: local (the default) or remote, plus a URL and token for the worker.
- The worker runs the unchanged upstream analysis code, and the results are stored like local ones.
- If the worker is unavailable, nothing is stored and that track gets a standard crossfade. The log says why.
- An optional look-ahead prepares the next queued track early, so its analysis is finished before the fade.

It has run on a Pi 4 for two days with a grouped Sonos and Cast player: every fade I logged was a smart one.

**Question:** would a remote backend like this fit the provider, and if so, would you prefer a generic HTTP backend in core, or a hook that lets another provider supply the analysis?
