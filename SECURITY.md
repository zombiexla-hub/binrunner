# Security

Binrunner runs locally. It opens no network listener and talks to Media Composer's API on 127.0.0.1. It makes two
kinds of outbound call: `music_registry` looks up a YouTube video title (oEmbed) when a music file name carries a video
id, and some search tools download their models from Hugging Face the first time they are used.

Tool results (transcripts, notes, bin contents, contact sheets) go to the MCP client you connect, and from there to its
AI provider. Check that your show allows this before you connect one.

**Report a problem privately** through GitHub's "Report a vulnerability" (Security tab) or info@lionrose.ai, not a public issue.
Especially wanted: any way a tool could write outside a configured `write_projects` folder, write to a bin Avid has
open, follow a path outside the allowed roots, or corrupt a bin.

Only the latest release is supported.
