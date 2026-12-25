# Broadcastify Live Audio Feed Catalog

How the scanner will get its audio under licence. Checked 2026-12-24.

The scanner uses the **Live Audio Feed Catalog** (licensed live feeds, flat monthly tier). It does not use the Calls
API, which is a separate product billed per call. An earlier version of this spec described the Calls API by mistake.

## Rules

- Run only on the licensed key. An ordinary or Premium login does not cover automated listening
  ([terms](https://www.broadcastify.com/terms/), section 9).
- Follow at most five feeds. That is what the $25/month tier covers.
- Publish text summaries only. Never publish or rebroadcast the audio.

## How the scanner connects

Tested 2026-12-24 with our key on feed 23058 (Cleveland Fire and EMS).

1. Sign a one-minute HS256 JWT with the key secret: header `kid` = key ID, payload `iss` = issuer, plus `iat` and `exp`.
2. `GET https://api.bcfy.io/feeds/v1/feed/<feedId>` with `Authorization: Bearer <jwt>`. The reply includes
   `relay_server`, `relay_mount` and `online`.
3. Play `https://<relay_server>/<relay_mount>`. Keep that address private: it must not appear in logs, error
   messages, alarms or the status file.

The scanner repeats the lookup each time it reconnects, in case the address changes. It still cuts each feed into
blocks and keeps one connection per feed.

A 401 (bad key) or "403 Blocked - TOS violation" applies to the whole account, so all feeds then share one attempt an
hour.

## Not confirmed yet

- The official reference (`https://bcfy.io/dev/docs/`) refuses automated readers. The steps above come from
  [Watch Duty's code](https://github.com/watch-duty/radio-transcription) and our own test. Watch Duty plays its feeds
  through `partner.broadcastify.com` with a separate token, which we have not been given.
- Whether the five feeds can be changed freely. The portal has no feed picker, so keep to the same five.
