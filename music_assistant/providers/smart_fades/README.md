# Smart Fades Provider

Audio analysis provider that detects **beats**, **downbeats**, **musical key**, **RMS energy**, **spectral centroid**, and **vocal activity** in real time using the [Beat This!](https://github.com/CPJKU/beat_this) neural network (CPJKU, ISMIR 2024), the S-KEY key detection model, and [FireRedVAD](https://github.com/FireRedTeam/FireRedVAD). The detected timing, tonal, and vocal information drives smart crossfade positioning in Music Assistant's playback queue.

## How it works

Beat This! is a transformer-based beat tracker that operates on log-mel spectrograms at 50 fps (frames per second). It was designed for offline use — process the entire audio file at once. This provider adapts it for **streaming** use inside Music Assistant's audio pipeline, where PCM arrives in 1-second chunks from the stream controller.

### Pipeline overview

```
PCM chunks (1s, any sample rate)
        │
        ├──────────────────────────────────┐
        ▼                                  ▼
   Buffer accumulator (10s blocks)    VQT feature extraction (per chunk)
        │                                  │
        ▼                                  ▼
   Streaming soxr resampling           [accumulate VQT features]
   → 22050 Hz mono                         │
        │                                  ▼
        ├──────────────┐             ChromaNet key inference
        ▼              ▼                   │
   Log-mel         RMS energy +            ▼
   extraction      spectral centroid   key + mode
   (delayed        (parallel)
    frames)
        │
        ▼
   [repeat for all blocks]
        │
        ▼
   Concatenate all feature blocks
        │
        ▼
   Beat This model inference (30s windows)
        │
        ▼
   DBN postprocessor (numba semi-Markov Viterbi decoding)
        │
        ▼
   beats[] + downbeats[] (timestamps in seconds)
```

### Key design decisions

#### 1. Streaming resampling (10-second blocks)

PCM arrives at the source sample rate (e.g. 44100 Hz) but Beat This! expects 22050 Hz. Resampling per 1-second chunk with a stateless resampler introduces edge artifacts because it pads each chunk independently. Instead, we accumulate 10 seconds of PCM and resample using a stateful `soxr.ResampleStream` that maintains filter state across blocks, eliminating block-boundary artifacts while matching the resampling quality of the offline reference pipeline.

#### 2. Delayed frame output in the feature extractor

The mel spectrogram uses `center=True` with `n_fft=1024`, meaning each frame needs 512 samples of context on both sides. At block boundaries, the last few frames would normally be computed with reflect-padded forward context instead of real audio.

To fix this, the feature extractor **delays the last 2 frames** (`ceil(512/441) = 2`) of each block. When the next block arrives, those frames are recomputed with real forward context from the new audio, producing spectrogram values identical to the offline pipeline. This is the single most important trick for streaming parity.

#### 3. Hop-aligned audio segments

The feature extractor aligns the start of each audio segment to a `hop_length` (441 sample) boundary. This ensures that segment-local frame indices map exactly to global frame positions via integer arithmetic, avoiding off-by-one errors that would cause 20ms beat shifts.

#### 4. Windowed model inference at finalize

Unlike the feature extraction (which runs incrementally per block), model inference runs on the concatenated features when the track ends. The Beat This! transformer (`small0` checkpoint) predicts a long track as fixed 30-second windows — the length it was trained on — overlapping by the 6 frames its predictions are unreliable on, which are then stitched back into one sequence. That windowing is Beat This!'s own (`split_piece` / `aggregate_prediction`); running the windows here rather than inside `Spect2Frames` gives identical results while keeping each offload short, so a finalize never holds the shared analysis slot for a whole track's inference. While a player is streaming, the provider also idles between windows for as long as the previous one took, so beat inference does not occupy a core continuously.

The DBN postprocessor, a reimplementation of madmom's `DBNDownBeatTrackingProcessor` using Viterbi decoding over a bar-pointer HMM, then converts the stitched frame-level logits to beat/downbeat timestamps in a single offload. Its Viterbi decoding needs the whole sequence and cannot be windowed.

If no beat or downbeat activation reaches the threshold, the decoder returns no beats. The provider reports `no rhythmic beat detected` whenever it finds fewer than two beats.

Inside a beat the HMM state advances one position per frame with no choice to make, so the decoder (a numba kernel) works one beat at a time instead of one state at a time. Prefix sums of the observation log densities give a whole beat's score in constant time, and only the tempo change at each beat boundary takes a max. The result matches frame-by-frame Viterbi over the same model up to floating-point rounding on exact ties. The kernel is compiled without a disk cache when the models load, so the first analyzed track does not wait for the compiler.

#### 5. Musical key detection (S-KEY)

Key detection runs in parallel with beat tracking. Each 1-second PCM chunk is independently resampled to 22050 Hz and passed through a Variable-Q Transform (VQT) to extract tonal features. At finalization, the accumulated VQT features are concatenated and fed into ChromaNet, which classifies the track into one of 24 keys (12 pitch classes x major/minor). Per-chunk VQT extraction uses stateless one-shot resampling because each chunk is processed independently — this cannot share the streaming resampler's session state.

#### 6. RMS energy and spectral centroid

Per-block RMS energy (100ms windows) and spectral centroid (per-hop-frame via torchaudio) are computed in parallel with mel spectrogram extraction. At finalization, both are interpolated to 1800 fixed bins spanning the track duration. RMS energy is peak-normalized, and spectral centroid is zeroed where energy is negligible to suppress noise-dominated regions.

#### 7. FireRed vocal activity

A dedicated stateful soxr stream resamples source PCM to 16kHz for FireRed AED. Online Kaldi fbank extraction uses the reference 80-bin, 25ms frame, 10ms shift configuration with fixed CMVN. The bundled model has 588,931 parameters and is about 2.3MB. FireRed inference runs concurrently with the sequential beat-then-key branch through the shared analysis worker limits. Long inputs are processed in bounded chunks with model context.

FireRed's `max(speech, singing)` probabilities are averaged at 100ms resolution, then resampled to 1800 fixed bins spanning the track duration for `AudioAnalysisData.vocal_activity`. FireRedVAD source and AED model weights are Apache-2.0 licensed; attribution is recorded in the project `NOTICE`.

## Remote analysis

The analysis can run on another machine instead, for servers that don't meet the requirements (see `resource_warning` in `strings.json`) or are better kept free for playback. The **Where to analyze** setting chooses where, and `setup()` sets up the provider class for it:

- `SmartFadesProvider` (`provider.py`): this machine, when it meets the requirements.
- `UnsupportedSmartFadesProvider` (`unsupported.py`): this machine, when it doesn't. The hardware check no longer fails the setup: the provider loads, so its settings can still be opened to choose a remote worker, but it declines every track and logs why once.
- `RemoteSmartFadesProvider` (`remote.py`): a remote worker. It skips the hardware check and imports no torch.

All three are ordinary audio analysis providers with the same settings (`config.py`), including a status line saying whether analysis can run and why not. Changing where to analyze, or the worker, reloads the provider.

With a remote worker, each track goes:

```
PCM chunks (1s)
        │
        ▼
   ffmpeg: mono FLAC, encoded as the track streams
        │
        ▼  POST /v1/analyze (when the track ends)
   Worker (worker.py): SmartFadesProvider, as above
        │
        ▼
   AudioAnalysisData, stored like a local analysis
```

The worker runs from the Music Assistant image of the same version (`Dockerfile.smart-fades-worker`), so it analyzes with the same code and models. It analyzes one track at a time; the provider sends at most two at once.

### Running a worker

The worker image is the server image of the same version, with the Beat This! checkpoint (which the server downloads on first use) baked in, so the worker needs no persistent storage or internet access. From a checkout of this repository at the server's version, on any machine that meets the requirements above:

```bash
docker build -f Dockerfile.smart-fades-worker \
    --build-arg BASE_IMAGE=ghcr.io/music-assistant/server:<the server's version> \
    -t smart-fades-worker .
docker run -d --restart unless-stopped -p 8080:8080 \
    -e SMART_FADES_WORKER_TOKEN=<a long random token> smart-fades-worker
```

Then, in the Smart Fades settings, set **Where to analyze** to *Remote worker*, **Worker URL** to `http://<that machine>:8080` and **Worker token** to the same token. The status line shows whether the worker can be used.

`PORT` (default 8080) and `SMART_FADES_WORKER_LOG_LEVEL` (default `INFO`) can also be set. The models load in the background when the worker starts; until they have, `/v1/analyze` answers 503.

### Worker API

Any server that implements this can be a worker, for example one hosted elsewhere in front of the command above. Every request has the header `Authorization: Bearer <token>`.

| Request | Answer |
| --- | --- |
| `GET /v1/info` | `{"protocol": "1.0", "analysis_version": 3, "music_assistant_version": "..."}`: the provider uses the worker only if `analysis_version` matches its own, and shows the rest in its status. |
| `POST /v1/analyze`, body: the track as mono FLAC (`Content-Type: audio/flac`), headers `X-Smart-Fades-Analysis-Version` and `X-Smart-Fades-Sample-Rate` (of the FLAC) | `{"analysis": {...}}`: an `AudioAnalysisData` as a dict (`to_dict()`). |

Errors are JSON, `{"error": "<reason>"}`: 401 for a wrong token, 409 for another analysis version, 400 for a missing header or audio that can't be decoded, 422 when the analysis fails (as `AudioAnalysisError`), and 503 while the models load or if they failed to.

Every request carries the worker's token and the expected `analysis_version`; the worker refuses a different version, so a server and worker of different releases never store a mismatched analysis. The provider checks the worker when it loads, and again before a track once the last check is old (30 minutes after a success, 1 minute after a failure).

When the worker can't be used (unreachable, wrong token, another analysis version), the track is not analyzed and gets a standard crossfade. This is logged once when it starts and once when it ends, and it is not recorded as an analysis failure, so the track is analyzed on a later play. A failure the analysis itself reports, such as no beat found, comes back as HTTP 422 and is recorded as it would be locally. A server error or dropped connection is retried once, as it is often a worker that is (re)starting.

The worker serves plain HTTP. Beyond a trusted local network, put it behind HTTPS.

### Look-ahead

A smart fade needs both tracks analyzed, and analysis runs on a track's audio buffer as it fills. Music Assistant prepares the next track's buffer only shortly before the fade, which leaves a worker too little time, so the first fade into a new track would be a standard one. With the **Analyze the next track ahead** setting (`look_ahead`, on by default), `lookahead.py` asks for that buffer early instead, through `prepare_next_audio_buffer`, the call Music Assistant uses itself. Playback then reuses the buffer, so the track is still downloaded once.

Every 10 seconds it looks at each playing queue that will smart-fade. It follows the item the stream produces (`index_in_buffer`), not the one heard, as the fade is planned when the stream reaches the end of an item, which can be a minute or more ahead on players that buffer a lot. 15 seconds after the stream starts an item, once that item's own buffer is ready, it prepares the next one, unless an analysis of it is stored already. Until the next track is played, its prepared buffer is kept from expiring.
