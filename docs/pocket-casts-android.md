# Pocket Casts Android

A standalone [Pocket Casts](https://pocketcasts.com/) Android build that connects to a MinusPod server to play MinusPod's ad-free audio, transcripts, and chapters. The build patches are maintained in [`pupontech/pocket-casts-patches`](https://github.com/pupontech/pocket-casts-patches), not in this repository, so they stay continuously tested against upstream Pocket Casts.

[< Docs index](README.md) | [Project README](../README.md)

---

## What it adds

When the build is connected to a MinusPod server, each episode gains:

- **Ad-free audio** - streaming and downloads use MinusPod's processed audio, with automatic fallback to the publisher's audio when an episode is not available from MinusPod.
- **Transcripts** - MinusPod's transcript appears in the episode reader.
- **Chapters and an offline chapter cache** - MinusPod's chapters, cached for offline use, without modifying the publisher's own chapters.
- **Independent MinusPod settings** - a server URL, feed key, and connection test. These are separate from the build's local ad skipping and E-Ink theme, which are independent patch series.

## Quick start

Build the APK from [`pupontech/pocket-casts-patches`](https://github.com/pupontech/pocket-casts-patches):

```bash
git clone https://github.com/pupontech/pocket-casts-patches.git
git clone https://github.com/Automattic/pocket-casts-android.git
cd pocket-casts-android
git switch -c local/patches "$(cat ../pocket-casts-patches/UPSTREAM_BASE)"
bash ../pocket-casts-patches/apply.sh minuspod
```

Then build the `debugProd` variant with the project's Gradle wrapper and install the APK. The patch repository's [implementation guide](https://github.com/pupontech/pocket-casts-patches/blob/main/docs/implement.md) covers the build, tests, and handoff, and its [patch compatibility workflow](https://github.com/pupontech/pocket-casts-patches/blob/main/.github/workflows/patch-compat-check.yml) replays every patch series against the pinned upstream commit on every push and pull request.

The patches are maintained in [`pupontech/pocket-casts-patches`](https://github.com/pupontech/pocket-casts-patches) rather than duplicated here, so they stay continuously tested against upstream Pocket Casts.

---

[< Docs index](README.md) | [Project README](../README.md)
