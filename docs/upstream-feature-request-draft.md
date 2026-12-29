<!--
Draft only. Under the Open Home Foundation AI policy, post this yourself, in your own words,
after checking every claim. Don't let a tool post it. Feature requests go in
https://github.com/music-assistant/support/discussions/new?category=feature-requests-and-ideas.
Keep it short; maintainers asked for the minimum needed to get the intent across.
-->

# Smart Fades: option to run the analysis on another machine

**What:** an option in the Smart Fades provider to send the analysis to a remote worker, not run it locally. The default stays local and behaves exactly as it does today.

**Why:** Smart Fades' analysis needs AVX2 and a fair amount of RAM, so it can't run on a Raspberry Pi or on many low-power NAS CPUs, which are common places to run Music Assistant. Playback on those machines is fine; only the analysis is too heavy.

**What I've tried:** I run a fork of the Smart Fades provider with these changes:
- A "processing mode" setting: local (the default) or remote, plus a URL and token for the worker.
- The worker runs the unchanged upstream analysis code, and the results are stored like local ones.
- If the worker is unavailable, nothing is stored and that track gets a standard crossfade. The log says why.
- An optional look-ahead prepares the next queued track early, so its analysis is finished before the fade.

It has run on a Pi 4 for two days with a grouped Sonos and Cast player: every fade I logged was a smart one.

**Question:** would a remote backend like this fit the provider, and if so, would you prefer a generic HTTP backend in core, or a hook that lets another provider supply the analysis?
