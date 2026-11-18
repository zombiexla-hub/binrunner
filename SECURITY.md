# Security

Binrunner runs locally. It opens no network listener, sends nothing off the machine, and talks only to Media
Composer's API on 127.0.0.1. The one outbound call is optional: `music_registry` may look up a YouTube video title
(oEmbed) when a music file name carries a video id.

**Report a problem privately** through GitHub's "Report a vulnerability" (Security tab), not a public issue.
Especially wanted: any way a tool could write outside a configured `write_projects` sandbox, write to a bin Avid has
open, follow a path outside the allowed roots, or corrupt a bin.

Only the latest release is supported.
