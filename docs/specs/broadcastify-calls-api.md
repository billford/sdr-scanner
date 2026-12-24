# Broadcastify Calls API

How the scanner gets its audio, and what that is based on. Checked 2026-12-24.

## Why the live feeds were dropped

Broadcastify's [terms](https://www.broadcastify.com/terms/) (section 9, updated 2026-07-22) say an ordinary account,
Premium included, covers only personal listening through its own site and apps. Automated access, recording,
transcription and AI processing all need a licence from the developer program at bcfy.io, which provides this API.

## How sure we are

The official reference (`https://bcfy.io/dev/docs/`) and help pages refuse automated readers, so they have **not** been
read for this document; help-page facts come from search summaries. The details below come from public third-party clients. **Nothing here has been tested with our own key yet.**

| Detail | Source |
|---|---|
| Endpoint, token format, `groups`/`pos`, response fields | [radio-feed-watch], [austin-incident-map] and [firewall] agree |
| 5-second minimum between requests | [firewall], [rf-gateway] |
| One group per request (docs say 5, but more than one returned nothing) | [firewall], measured |
| `playlist_uuid` parameter | [firewall], [rf-gateway]; no client seen using it successfully |
| About $0.0006 per call record; $5 minimum top-up | [firewall], measured; top-up from a summary of the help page |

## Requests

- **Token:** HS256 JWT signed with the key secret. Header `kid` = key ID. Payload `iss` = application ID, `iat`,
  `exp`, plus `sub` (numeric user ID) and `utk` (user token) when acting for a user.
- **Sign in:** `POST https://api.bcfy.io/common/v1/auth` with form fields `username` and `password`. Returns `uid`,
  `token`, `exp`. Needed for everything but public playlists.
- **Live calls:** `GET https://api.bcfy.io/calls/v1/live/` with one of `playlist_uuid` or `groups`
  (`systemId-talkgroup`), and `pos` (only calls newer than this Unix time). Returns `calls` and `lastPos`.
- **Call fields used:** `url`, `ts`, `groupId`, `descr`. The audio file needs no token.
- **Refusals:** 401 key or sign-in, 402 balance used up, 403 not allowed, 429 too fast. Some errors arrive as status
  200 with an `errors` list.

## Choices

- **Position trails the clock by 30 seconds.** Calls are published after they end, so following the newest call
  exactly loses long ones. A call inside that window can be billed more than once; it is processed once.
- **No history on startup, at most 15 minutes after an outage**, because every record is billed.
- **Each call is transcribed on its own.** The old feeds were cut into 60-second blocks, so an incident spread over
  several short transmissions now has less context for the classifier. Watch for this once real calls arrive.

## Open questions

- **Public posting.** The help page, as summarised by search, allows transcription and AI use under the licence, but nothing found
  covers publishing AI-written summaries on a public site and Facebook. Confirm in writing with Broadcastify.
- **Which talkgroups to follow.** Broadcastify lists GCRCN as system 7337 and Ohio MARCS-IP as 6643.

[radio-feed-watch]: https://github.com/ifnull/radio-feed-watch
[austin-incident-map]: https://github.com/arjohnsonn/austin-incident-map
[firewall]: https://github.com/Ethan-Ka/firewall
[rf-gateway]: https://github.com/hbohatix/rf-gateway/pull/5
