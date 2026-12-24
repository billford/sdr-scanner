# Broadcastify Live Audio Feed Catalog

How the scanner will get its audio under licence. Checked 2026-12-24.

The scanner uses the **Live Audio Feed Catalog** (licensed live feeds, flat monthly tier). It does not use the Calls
API, which is a separate product billed per call. An earlier version of this spec described the Calls API by mistake.

## Rules

- Run only on the licensed key. An ordinary or Premium login does not cover automated listening
  ([terms](https://www.broadcastify.com/terms/), section 9).
- Publish text summaries only. Never publish or rebroadcast the audio.

## What changes in the scanner

The design stays the same: continuous feeds, cut into 60-second blocks, one connection per feed. What changes:

- **Login:** the licensed key replaces the Premium username and password.
- **Feed list:** it must match the feeds selected in the developer portal. The default list has 13.

## Not confirmed yet

The official reference (`https://bcfy.io/dev/docs/`) refuses automated readers. The one public project found using
licensed feeds, [Watch Duty](https://github.com/watch-duty/radio-transcription), connects like this:

    https://partner.broadcastify.com/<feedId>.mp3?xan=<token>&burst=0

Before writing the code, confirm in the portal:

1. The stream address for our tier.
2. Whether the API key is that token, or is used to request one, and whether it expires.
3. How many feeds the tier allows at once.

If the token does go in the address, it must be kept out of logs, error messages, alarms and the status file. The
current code writes the full feed address to all of them.
