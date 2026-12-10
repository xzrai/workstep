# Changelog

Notable user-facing changes are recorded here. WorkStep follows semantic versioning for tagged desktop releases.

## Unreleased

## 1.0.35

- Rework the engine settings experience with a dedicated configuration dialog, isolated Codex API providers, and per-engine module packages.
- Bridge MCP connectors into the Tau engine and support task execution engine overrides from the CLI.
- Improve live speech playback streaming, SCTP connectivity with native CRC32c checksums, and fast retransmit handling.
- Fix Mermaid diagram preview and PNG export, render interaction questions once, and refresh the README screenshots to the light-theme manual captures.
- Patch vulnerable build-tool dependencies in the desktop package.

<!-- release-commits:start -->
### Commits

- Use the light-theme manual screenshots in the READMEs ([2ac91c20](https://github.com/xzrai/workstep/commit/2ac91c2079e73ba66c7954a7b67b92350027feb5)).
- Make the git worktree path copyable ([8b4fb142](https://github.com/xzrai/workstep/commit/8b4fb1420f34914372d6f38702f86f829b902163)).
- Point all repository references to the xzrai account ([b12565c7](https://github.com/xzrai/workstep/commit/b12565c767f09141c0c0361dcced296525eaab70)).
- Render the interaction question once instead of twice ([0a7d51f8](https://github.com/xzrai/workstep/commit/0a7d51f88bddb03d4ff5259c64e3f0f003db201f)).
- Rework engine settings UI and fix Mermaid SVG/PNG rendering ([506b50a1](https://github.com/xzrai/workstep/commit/506b50a186eddcaf2ee2be840a910d23c1ecd57f)).
- Patch the vulnerable build-tool dependencies in the desktop package ([9f2cb90b](https://github.com/xzrai/workstep/commit/9f2cb90b8321d0876ffb1459786d635bb1bb1c89)).
- Bridge MCP connectors into the Tau engine and tighten tool call rendering ([e43afee9](https://github.com/xzrai/workstep/commit/e43afee94f76c4b7a53ea4a6b74bc71bd1f66f9d)).
- Give Codex API providers an isolated home ([733f53e1](https://github.com/xzrai/workstep/commit/733f53e108e6a035152df11970109b06161f3ec2)).
- Split engine modules into per-engine packages and withhold hosted web search ([ee23d516](https://github.com/xzrai/workstep/commit/ee23d516cfde4916be96db0d6fb241e1ecddbd15)).
- Refine engine login, quota handling and chat workflows ([314143d4](https://github.com/xzrai/workstep/commit/314143d4530532a4c87e6179b3c4c5c7edd92d4e)).
- Revisit deferred SCTP fast retransmits ([d9782cf4](https://github.com/xzrai/workstep/commit/d9782cf408a50a58bbe5764743b3e2742d9d6936)).
- Merge native SCTP CRC32c into dev ([e946dc16](https://github.com/xzrai/workstep/commit/e946dc169fd87785c64abba09b4445a8ac7eeb15)).
- Merge speech playback improvements into dev ([a5129fde](https://github.com/xzrai/workstep/commit/a5129fdea7dce027eb7253819f1267e3c2bf618f)).
- feat: improve chat workflows, engine runtime and P2P connectivity ([32a6e4de](https://github.com/xzrai/workstep/commit/32a6e4deae7e0098d5740ac668c92ae90ef369b2)).
- Use native CRC32c for SCTP checksums ([c334ffb8](https://github.com/xzrai/workstep/commit/c334ffb84757134c6d45ad88b5dc93e46f69182a)).
- Keep native CRC32c out of the speech playback merge ([55c269c0](https://github.com/xzrai/workstep/commit/55c269c058aa3613feb9cff2736c97712a6ad72b)).
- Stream the opening batch of live speech ([324198fa](https://github.com/xzrai/workstep/commit/324198fa8d3815cfbf4aaf2991b69c62e3fad049)).
- Preserve speech batches across retries and playback backpressure ([1c089e4e](https://github.com/xzrai/workstep/commit/1c089e4e6e3a4d6d6084de9e85fd7d462d6054d7)).
- Improve speech playback scheduling and local TTS streaming ([84fd66cd](https://github.com/xzrai/workstep/commit/84fd66cd1d352691ec42f8753cdc39e1855b5aa3)).
- Merge task execution engine override into dev ([adbcf99c](https://github.com/xzrai/workstep/commit/adbcf99c1e729639b3ba254f58e9f8ab3096ec5f)).
- docs: preserve mobile audit evidence as local paths ([9ff3de9a](https://github.com/xzrai/workstep/commit/9ff3de9a533f7cea03609bb019017e643cd0463c)).
- feat: support task execution engine overrides in CLI ([27ded084](https://github.com/xzrai/workstep/commit/27ded084ae89cc77312f84e9dbc87f586553ae91)).
- fix(gateway): improve mobile navigation and filter layout ([5402753a](https://github.com/xzrai/workstep/commit/5402753a040e9eac160d0ad9f856b806da47c0aa)).
- fix: wait for the Pages artifact from the current attempt ([5e2a8473](https://github.com/xzrai/workstep/commit/5e2a847356ee736c96bcbea8660e392560e889dc)).
<!-- release-commits:end -->

## 1.0.34

- Add conversation-specific Git worktrees and import expert teams into roundtables. Keep replies below the user supplements they used.
- Add a shared browser panel, provider accounts and per-account quotas, and CodeBuddy engine support.
- Let the digital assistant update its standing memory and refresh Codex context when that memory changes.
- Improve mobile previews and WebRTC reconnects, including recovery after Android returns to the foreground.
- Avoid Keychain prompts on ad-hoc signed macOS upgrades by disabling on-disk cookie encryption. Existing sessions may require signing in again.

<!-- release-commits:start -->
### Commits

- feat: add conversation worktrees and roundtable team import ([be5a967d](https://github.com/xzrai/workstep/commit/be5a967db1520898b2ee8aa0b25abd3c4773068b)).
- fix: refine reflection feedback and engine refresh ([3f09780d](https://github.com/xzrai/workstep/commit/3f09780dd55881da1b60bf1f8a528ee7b5956252)).
- fix: guard Codex standing-memory context rebuilds ([bcc27638](https://github.com/xzrai/workstep/commit/bcc276380808b2ad498c3d1519214d867c66f791)).
- fix: rebuild Codex threads when standing memory changes ([14c91023](https://github.com/xzrai/workstep/commit/14c91023b622538372a1786ec8bb93942f57c283)).
- feat: manage and refresh digital hub standing memory ([08b9996b](https://github.com/xzrai/workstep/commit/08b9996ba314ecaa7d9f2932a0bc3295d81d2326)).
- fix: refine browser sessions and engine controls ([cd2d4c4b](https://github.com/xzrai/workstep/commit/cd2d4c4bf8ef4b74f3f0df1ef86f2c9689fe735d)).
- fix: keep browser navigation in the compact layout rule ([6f1a07d5](https://github.com/xzrai/workstep/commit/6f1a07d531ef9d46a6e36068a28b0fa930a2218d)).
- Merge branch 'feat/digital-browser-panel' into dev ([c5d1ef1f](https://github.com/xzrai/workstep/commit/c5d1ef1f0350139d53499c6e2c6a240f9b709ff2)).
- feat: add a shared browser sidebar and pop-up ([bccccb85](https://github.com/xzrai/workstep/commit/bccccb8559d84061723d87ee5c65f8ce605105f7)).
- Merge branch 'feat/provider-accounts-and-quota' into dev ([239b96e0](https://github.com/xzrai/workstep/commit/239b96e0ac3afaa4e15e3df7302e4f2fcaf85687)).
- feat: show countdowns before account quota percentages ([0254668f](https://github.com/xzrai/workstep/commit/0254668f150973cc23911e3ba4debe7190024423)).
- fix: keep provider quota refresh beside its timestamp ([52e10b52](https://github.com/xzrai/workstep/commit/52e10b52e8052bfa6ec0d7a3a501b7ee0c61b021)).
- fix: improve mobile path previews and reconnect timing ([03f07e7b](https://github.com/xzrai/workstep/commit/03f07e7b261f931d759974614ec3f8609f7b83b0)).
- feat: show cached quota on provider cards ([21f78408](https://github.com/xzrai/workstep/commit/21f784085d59f63017cd6d28fc600ab282b1fc39)).
- test: follow the shared assistant streaming status component ([31971518](https://github.com/xzrai/workstep/commit/319715187c6db1e3caf85c8522447ecc3580908c)).
- feat: support engine provider accounts and scoped quota ([fc7f43b7](https://github.com/xzrai/workstep/commit/fc7f43b7bf761b1003749672d61ce997543dfd54)).
- fix: keep roundtable replies after user supplements ([5a7c2a19](https://github.com/xzrai/workstep/commit/5a7c2a199e05ba251f824a1702747d27e8fa4149)).
- fix: show elapsed time for WebRTC reconnect stages ([c4457c71](https://github.com/xzrai/workstep/commit/c4457c718f4fb0910160da17a770ae25090a3ffb)).
<!-- release-commits:end -->

## 1.0.33

- Add optional review and retry for chat replies. Preserve roundtable history and improve streaming and reconnects.
- Discover project skills and insert workflow variables directly into step prompts.
- Show direct connection timings and download progress, and make media preview recovery easier.
- Add safeguards for unlinking social accounts and speed up the website and manual.

<!-- release-commits:start -->
### Commits

- release: v1.0.32 ([7cef2340](https://github.com/xzrai/workstep/commit/7cef2340b6a486e40864a87a75f70119ea89d69d)).
- 1 ([1cbd8c67](https://github.com/xzrai/workstep/commit/1cbd8c6726f8a535c4e1703d3154d83d6f70c00c)).
- chore: prepare WorkStep 1.0.32 release candidate ([94f8848d](https://github.com/xzrai/workstep/commit/94f8848de33de374a59ab8e4b772a2eae9ca5a3f)).
- fix: refine workflow prompt editing, review context, and release checks ([fdeee809](https://github.com/xzrai/workstep/commit/fdeee809848b9491c8e6be770476a4513ae2b8f8)).
- fix: discover project skills and stabilize chat input ([88d00341](https://github.com/xzrai/workstep/commit/88d003411ee170fdf411aa72ec17271840f63c85)).
- fix: improve chat review, direct playback, and release diagnostics ([d0c3e3fc](https://github.com/xzrai/workstep/commit/d0c3e3fcc3552cc1badc8dfe1b0c8582cc71ab12)).
- 1 ([aa985555](https://github.com/xzrai/workstep/commit/aa985555d489cc9ea3ebb8ca6997e26d9b1b9b53)).
- release: v1.0.31 ([5d0bf1df](https://github.com/xzrai/workstep/commit/5d0bf1df370920b4bae6b6701f707590186e95c9)).
- fix: improve chat review flow and connection diagnostics ([24929bfa](https://github.com/xzrai/workstep/commit/24929bfa896721d2e03fb16b5e9566f250b3ab1f)).
- release: v1.0.30 ([f1fde57f](https://github.com/xzrai/workstep/commit/f1fde57fa38b6237a0f252c46a20c2f6afe4ee98)).
- fix: run chat response reviews through shared engines ([e6aa3004](https://github.com/xzrai/workstep/commit/e6aa300432f4ae92b71fb6690762448911197007)).
- docs: fix local-only prototype links in release checks ([6c064476](https://github.com/xzrai/workstep/commit/6c06447655889df5fdcd94e872af78ab5f470e21)).
- fix: preserve release audit reports from container scans ([53405499](https://github.com/xzrai/workstep/commit/5340549954f8da267f998d84f2e44046d4a9b419)).
- release: v1.0.29 ([0dae719c](https://github.com/xzrai/workstep/commit/0dae719ce91381cc70adfbfaaddcc60bf04165aa)).
- fix: improve mobile chat sending and Android diagnostic fallback ([ba158bd2](https://github.com/xzrai/workstep/commit/ba158bd26db7dda1b70b7284e47c0cb8cb41e68a)).
- fix: streamline releases and update the Web sanitizer ([a6277fb2](https://github.com/xzrai/workstep/commit/a6277fb2f1804f17186f780ff3f9f0c109ed2f26)).
- feat: add chat response review and improve WebRTC reconnect ([9ab3953e](https://github.com/xzrai/workstep/commit/9ab3953ef02da8d5c682fdca9e7ffe35fc1b6fb2)).
- feat: automate unified application releases ([f3d1ec91](https://github.com/xzrai/workstep/commit/f3d1ec912c1d164b754125ff73fac2f2086720f9)).
- fix: sort disabled roundtable members after active members ([cfee33e2](https://github.com/xzrai/workstep/commit/cfee33e22c640161dcf6be59e785ff948b40364a)).
- fix: preserve roundtable history, improve streaming and remove mobile client ([622a2095](https://github.com/xzrai/workstep/commit/622a2095050fba23f926a1bb80f225c66f29d2b6)).
- Merge remote-tracking branch 'origin/main' ([2c64410c](https://github.com/xzrai/workstep/commit/2c64410c62fb21db35146f1598fa698ae8ca6984)).
- feat: integrate workspace, roundtable and gateway improvements ([a7e821a1](https://github.com/xzrai/workstep/commit/a7e821a18a04157184170e14260841c00e69c7bb)).
- Keep landing styles in the first response on Pages ([2bbaa1ff](https://github.com/xzrai/workstep/commit/2bbaa1ff4b96390e6b0df75108937c0e496d82c8)).
- Optimize homepage delivery and load manual translations on demand ([f5b7da03](https://github.com/xzrai/workstep/commit/f5b7da034b88865266b2900913d787c9b7bd80ac)).
- feat: add admin social account unlinking and refine roundtable experience ([ed3cdbee](https://github.com/xzrai/workstep/commit/ed3cdbee406c70ce1513f54f63ca7984dd045225)).
- Merge branch 'dev' ([bf35954e](https://github.com/xzrai/workstep/commit/bf35954ee150e2352b3b0efd5387f3350be29756)).
- feat: integrate roundtable avatars, social login and localized direct access ([04975477](https://github.com/xzrai/workstep/commit/04975477ecc93e83f49fd81049751ff08a24d1c1)).
- docs(website): unify manual screenshots and remove stray branding ([9ed10f12](https://github.com/xzrai/workstep/commit/9ed10f12f2b38f324c93037ee36cc8af3553f37f)).
- docs: record original v1.0.28 Linux installation acceptance ([6f927ed8](https://github.com/xzrai/workstep/commit/6f927ed8bce81728aa3a957e3f1f35a35b4e807d)).
- test: observe Linux deep-link navigation before wrapper cleanup ([41a857ef](https://github.com/xzrai/workstep/commit/41a857efc6484da8eb8e956c5d9ecdc74e84a4ff)).
- ci: permit Linux acceptance to read unpublished release assets ([062ac2d1](https://github.com/xzrai/workstep/commit/062ac2d15c43e8d95b622ae806db2b00f35a4519)).
- test: verify original Linux AppImage installation and upgrades ([66f6b77f](https://github.com/xzrai/workstep/commit/66f6b77ff00498fe66aa158df3ed0bb6a2bb26ff)).
- ci: allow macOS packaging and cache cleanup to finish ([228ea56e](https://github.com/xzrai/workstep/commit/228ea56e2543b6d64d5b6463f49079ad33d8248a)).
- ci: prepare scratch directories before desktop dependency checks ([d26018e6](https://github.com/xzrai/workstep/commit/d26018e6a411cb284a6c2bb53d4150ae4a0c007a)).
- fix: accept cache-versioned bootstrap assets during image verification ([f7c00ae9](https://github.com/xzrai/workstep/commit/f7c00ae99ff9570120a6ac394efdb578a61cc212)).
<!-- release-commits:end -->

## 1.0.32

- Add optional review and retry for chat replies. Preserve roundtable history and improve streaming and reconnects.
- Discover project skills and insert workflow variables directly into step prompts.
- Show direct connection timings and download progress, and make media preview recovery easier.
- Add safeguards for unlinking social accounts and speed up the website and manual.

<!-- release-commits:start -->
### Commits

- 1 ([1cbd8c67](https://github.com/xzrai/workstep/commit/1cbd8c6726f8a535c4e1703d3154d83d6f70c00c)).
- chore: prepare WorkStep 1.0.32 release candidate ([94f8848d](https://github.com/xzrai/workstep/commit/94f8848de33de374a59ab8e4b772a2eae9ca5a3f)).
- fix: refine workflow prompt editing, review context, and release checks ([fdeee809](https://github.com/xzrai/workstep/commit/fdeee809848b9491c8e6be770476a4513ae2b8f8)).
- fix: discover project skills and stabilize chat input ([88d00341](https://github.com/xzrai/workstep/commit/88d003411ee170fdf411aa72ec17271840f63c85)).
- fix: improve chat review, direct playback, and release diagnostics ([d0c3e3fc](https://github.com/xzrai/workstep/commit/d0c3e3fcc3552cc1badc8dfe1b0c8582cc71ab12)).
- 1 ([aa985555](https://github.com/xzrai/workstep/commit/aa985555d489cc9ea3ebb8ca6997e26d9b1b9b53)).
- release: v1.0.31 ([5d0bf1df](https://github.com/xzrai/workstep/commit/5d0bf1df370920b4bae6b6701f707590186e95c9)).
- fix: improve chat review flow and connection diagnostics ([24929bfa](https://github.com/xzrai/workstep/commit/24929bfa896721d2e03fb16b5e9566f250b3ab1f)).
- release: v1.0.30 ([f1fde57f](https://github.com/xzrai/workstep/commit/f1fde57fa38b6237a0f252c46a20c2f6afe4ee98)).
- fix: run chat response reviews through shared engines ([e6aa3004](https://github.com/xzrai/workstep/commit/e6aa300432f4ae92b71fb6690762448911197007)).
- docs: fix local-only prototype links in release checks ([6c064476](https://github.com/xzrai/workstep/commit/6c06447655889df5fdcd94e872af78ab5f470e21)).
- fix: preserve release audit reports from container scans ([53405499](https://github.com/xzrai/workstep/commit/5340549954f8da267f998d84f2e44046d4a9b419)).
- release: v1.0.29 ([0dae719c](https://github.com/xzrai/workstep/commit/0dae719ce91381cc70adfbfaaddcc60bf04165aa)).
- fix: improve mobile chat sending and Android diagnostic fallback ([ba158bd2](https://github.com/xzrai/workstep/commit/ba158bd26db7dda1b70b7284e47c0cb8cb41e68a)).
- fix: streamline releases and update the Web sanitizer ([a6277fb2](https://github.com/xzrai/workstep/commit/a6277fb2f1804f17186f780ff3f9f0c109ed2f26)).
- feat: add chat response review and improve WebRTC reconnect ([9ab3953e](https://github.com/xzrai/workstep/commit/9ab3953ef02da8d5c682fdca9e7ffe35fc1b6fb2)).
- feat: automate unified application releases ([f3d1ec91](https://github.com/xzrai/workstep/commit/f3d1ec912c1d164b754125ff73fac2f2086720f9)).
- fix: sort disabled roundtable members after active members ([cfee33e2](https://github.com/xzrai/workstep/commit/cfee33e22c640161dcf6be59e785ff948b40364a)).
- fix: preserve roundtable history, improve streaming and remove mobile client ([622a2095](https://github.com/xzrai/workstep/commit/622a2095050fba23f926a1bb80f225c66f29d2b6)).
- Merge remote-tracking branch 'origin/main' ([2c64410c](https://github.com/xzrai/workstep/commit/2c64410c62fb21db35146f1598fa698ae8ca6984)).
- feat: integrate workspace, roundtable and gateway improvements ([a7e821a1](https://github.com/xzrai/workstep/commit/a7e821a18a04157184170e14260841c00e69c7bb)).
- Keep landing styles in the first response on Pages ([2bbaa1ff](https://github.com/xzrai/workstep/commit/2bbaa1ff4b96390e6b0df75108937c0e496d82c8)).
- Optimize homepage delivery and load manual translations on demand ([f5b7da03](https://github.com/xzrai/workstep/commit/f5b7da034b88865266b2900913d787c9b7bd80ac)).
- feat: add admin social account unlinking and refine roundtable experience ([ed3cdbee](https://github.com/xzrai/workstep/commit/ed3cdbee406c70ce1513f54f63ca7984dd045225)).
- Merge branch 'dev' ([bf35954e](https://github.com/xzrai/workstep/commit/bf35954ee150e2352b3b0efd5387f3350be29756)).
- feat: integrate roundtable avatars, social login and localized direct access ([04975477](https://github.com/xzrai/workstep/commit/04975477ecc93e83f49fd81049751ff08a24d1c1)).
- docs(website): unify manual screenshots and remove stray branding ([9ed10f12](https://github.com/xzrai/workstep/commit/9ed10f12f2b38f324c93037ee36cc8af3553f37f)).
- docs: record original v1.0.28 Linux installation acceptance ([6f927ed8](https://github.com/xzrai/workstep/commit/6f927ed8bce81728aa3a957e3f1f35a35b4e807d)).
- test: observe Linux deep-link navigation before wrapper cleanup ([41a857ef](https://github.com/xzrai/workstep/commit/41a857efc6484da8eb8e956c5d9ecdc74e84a4ff)).
- ci: permit Linux acceptance to read unpublished release assets ([062ac2d1](https://github.com/xzrai/workstep/commit/062ac2d15c43e8d95b622ae806db2b00f35a4519)).
- test: verify original Linux AppImage installation and upgrades ([66f6b77f](https://github.com/xzrai/workstep/commit/66f6b77ff00498fe66aa158df3ed0bb6a2bb26ff)).
- ci: allow macOS packaging and cache cleanup to finish ([228ea56e](https://github.com/xzrai/workstep/commit/228ea56e2543b6d64d5b6463f49079ad33d8248a)).
- ci: prepare scratch directories before desktop dependency checks ([d26018e6](https://github.com/xzrai/workstep/commit/d26018e6a411cb284a6c2bb53d4150ae4a0c007a)).
- fix: accept cache-versioned bootstrap assets during image verification ([f7c00ae9](https://github.com/xzrai/workstep/commit/f7c00ae99ff9570120a6ac394efdb578a61cc212)).
<!-- release-commits:end -->

## 1.0.31

### Highlights

- Send a new message during automatic chat review to stop the current review and start the next turn. Inspect the captured prompt for completed review and revision messages.
- Open recent mobile conversations sooner by loading chat history before background connector and quota requests.
- Diagnose slow requests with separate wait, response-processing, and server timings. Direct connection diagnostics retain both WebRTC and UDP attempt failures.

- Run automatic chat review and revisions through the shared engine adapters. Choose an engine with native sign-in or a configured provider, and see the model reported for each review or revision.

- Turn on automatic review in a regular chat to have a selected model check each response against your instructions and request revisions when needed.
- Keep roundtable history attributable after a member is removed, place inactive members after active members, and make streamed messages easier to follow.
- Keep the workbench visible during WebRTC reconnection and show each connection stage, elapsed time, and a retry action if reconnection fails. Zoom in on file and artifact images with a double-click or double-tap.
- Let users unlink their own GitHub or Google account in the gateway. Administrators can manage linked accounts with password verification and safeguards that preserve a sign-in method.
- Load website manual translations on demand and show the homepage styles in the initial response.
- Update the HTML sanitizer used by Mermaid diagrams and rich-text rendering.
- Dismiss the mobile keyboard after sending a chat message, preserve input-method composition on send, and keep existing replies stable while editing a draft.
- Keep Android diagnostic logs available when the workbench page does not respond, and offer the native log viewer if the diagnostics screen does not load.

### Downloads

- Build the desktop installers, Android APK, iOS device app, Web bundles, and server source bundle from the same release tag.
- The Android APK and iOS device app require signing before installation. The legacy mobile client has been retired. The native Android and iOS apps remain available.

<!-- release-commits:start -->
### Commits

- fix: improve chat review flow and connection diagnostics ([24929bfa](https://github.com/xzrai/workstep/commit/24929bfa896721d2e03fb16b5e9566f250b3ab1f)).
- release: v1.0.30 ([f1fde57f](https://github.com/xzrai/workstep/commit/f1fde57fa38b6237a0f252c46a20c2f6afe4ee98)).
- fix: run chat response reviews through shared engines ([e6aa3004](https://github.com/xzrai/workstep/commit/e6aa300432f4ae92b71fb6690762448911197007)).
- docs: fix local-only prototype links in release checks ([6c064476](https://github.com/xzrai/workstep/commit/6c06447655889df5fdcd94e872af78ab5f470e21)).
- fix: preserve release audit reports from container scans ([53405499](https://github.com/xzrai/workstep/commit/5340549954f8da267f998d84f2e44046d4a9b419)).
- release: v1.0.29 ([0dae719c](https://github.com/xzrai/workstep/commit/0dae719ce91381cc70adfbfaaddcc60bf04165aa)).
- fix: improve mobile chat sending and Android diagnostic fallback ([ba158bd2](https://github.com/xzrai/workstep/commit/ba158bd26db7dda1b70b7284e47c0cb8cb41e68a)).
- fix: streamline releases and update the Web sanitizer ([a6277fb2](https://github.com/xzrai/workstep/commit/a6277fb2f1804f17186f780ff3f9f0c109ed2f26)).
- feat: add chat response review and improve WebRTC reconnect ([9ab3953e](https://github.com/xzrai/workstep/commit/9ab3953ef02da8d5c682fdca9e7ffe35fc1b6fb2)).
- feat: automate unified application releases ([f3d1ec91](https://github.com/xzrai/workstep/commit/f3d1ec912c1d164b754125ff73fac2f2086720f9)).
- fix: sort disabled roundtable members after active members ([cfee33e2](https://github.com/xzrai/workstep/commit/cfee33e22c640161dcf6be59e785ff948b40364a)).
- fix: preserve roundtable history, improve streaming and remove mobile client ([622a2095](https://github.com/xzrai/workstep/commit/622a2095050fba23f926a1bb80f225c66f29d2b6)).
- Merge remote-tracking branch 'origin/main' ([2c64410c](https://github.com/xzrai/workstep/commit/2c64410c62fb21db35146f1598fa698ae8ca6984)).
- feat: integrate workspace, roundtable and gateway improvements ([a7e821a1](https://github.com/xzrai/workstep/commit/a7e821a18a04157184170e14260841c00e69c7bb)).
- Keep landing styles in the first response on Pages ([2bbaa1ff](https://github.com/xzrai/workstep/commit/2bbaa1ff4b96390e6b0df75108937c0e496d82c8)).
- Optimize homepage delivery and load manual translations on demand ([f5b7da03](https://github.com/xzrai/workstep/commit/f5b7da034b88865266b2900913d787c9b7bd80ac)).
- feat: add admin social account unlinking and refine roundtable experience ([ed3cdbee](https://github.com/xzrai/workstep/commit/ed3cdbee406c70ce1513f54f63ca7984dd045225)).
- Merge branch 'dev' ([bf35954e](https://github.com/xzrai/workstep/commit/bf35954ee150e2352b3b0efd5387f3350be29756)).
- feat: integrate roundtable avatars, social login and localized direct access ([04975477](https://github.com/xzrai/workstep/commit/04975477ecc93e83f49fd81049751ff08a24d1c1)).
- docs(website): unify manual screenshots and remove stray branding ([9ed10f12](https://github.com/xzrai/workstep/commit/9ed10f12f2b38f324c93037ee36cc8af3553f37f)).
- docs: record original v1.0.28 Linux installation acceptance ([6f927ed8](https://github.com/xzrai/workstep/commit/6f927ed8bce81728aa3a957e3f1f35a35b4e807d)).
- test: observe Linux deep-link navigation before wrapper cleanup ([41a857ef](https://github.com/xzrai/workstep/commit/41a857efc6484da8eb8e956c5d9ecdc74e84a4ff)).
- ci: permit Linux acceptance to read unpublished release assets ([062ac2d1](https://github.com/xzrai/workstep/commit/062ac2d15c43e8d95b622ae806db2b00f35a4519)).
- test: verify original Linux AppImage installation and upgrades ([66f6b77f](https://github.com/xzrai/workstep/commit/66f6b77ff00498fe66aa158df3ed0bb6a2bb26ff)).
- ci: allow macOS packaging and cache cleanup to finish ([228ea56e](https://github.com/xzrai/workstep/commit/228ea56e2543b6d64d5b6463f49079ad33d8248a)).
- ci: prepare scratch directories before desktop dependency checks ([d26018e6](https://github.com/xzrai/workstep/commit/d26018e6a411cb284a6c2bb53d4150ae4a0c007a)).
- fix: accept cache-versioned bootstrap assets during image verification ([f7c00ae9](https://github.com/xzrai/workstep/commit/f7c00ae99ff9570120a6ac394efdb578a61cc212)).
<!-- release-commits:end -->

## 1.0.30

### Highlights

- Run automatic chat review and revisions through the shared engine adapters. Choose an engine with native sign-in or a configured provider, and see the model reported for each review or revision.

- Turn on automatic review in a regular chat to have a selected model check each response against your instructions and request revisions when needed.
- Keep roundtable history attributable after a member is removed, place inactive members after active members, and make streamed messages easier to follow.
- Keep the workbench visible during WebRTC reconnection and show each connection stage, elapsed time, and a retry action if reconnection fails. Zoom in on file and artifact images with a double-click or double-tap.
- Let users unlink their own GitHub or Google account in the gateway. Administrators can manage linked accounts with password verification and safeguards that preserve a sign-in method.
- Load website manual translations on demand and show the homepage styles in the initial response.
- Update the HTML sanitizer used by Mermaid diagrams and rich-text rendering.
- Dismiss the mobile keyboard after sending a chat message, preserve input-method composition on send, and keep existing replies stable while editing a draft.
- Keep Android diagnostic logs available when the workbench page does not respond, and offer the native log viewer if the diagnostics screen does not load.

### Downloads

- Build the desktop installers, Android APK, iOS device app, Web bundles, and server source bundle from the same release tag.
- The Android APK and iOS device app require signing before installation. The legacy mobile client has been retired. The native Android and iOS apps remain available.

<!-- release-commits:start -->
### Commits

- fix: run chat response reviews through shared engines ([e6aa3004](https://github.com/xzrai/workstep/commit/e6aa300432f4ae92b71fb6690762448911197007)).
- docs: fix local-only prototype links in release checks ([6c064476](https://github.com/xzrai/workstep/commit/6c06447655889df5fdcd94e872af78ab5f470e21)).
- fix: preserve release audit reports from container scans ([53405499](https://github.com/xzrai/workstep/commit/5340549954f8da267f998d84f2e44046d4a9b419)).
- release: v1.0.29 ([0dae719c](https://github.com/xzrai/workstep/commit/0dae719ce91381cc70adfbfaaddcc60bf04165aa)).
- fix: improve mobile chat sending and Android diagnostic fallback ([ba158bd2](https://github.com/xzrai/workstep/commit/ba158bd26db7dda1b70b7284e47c0cb8cb41e68a)).
- fix: streamline releases and update the Web sanitizer ([a6277fb2](https://github.com/xzrai/workstep/commit/a6277fb2f1804f17186f780ff3f9f0c109ed2f26)).
- feat: add chat response review and improve WebRTC reconnect ([9ab3953e](https://github.com/xzrai/workstep/commit/9ab3953ef02da8d5c682fdca9e7ffe35fc1b6fb2)).
- feat: automate unified application releases ([f3d1ec91](https://github.com/xzrai/workstep/commit/f3d1ec912c1d164b754125ff73fac2f2086720f9)).
- fix: sort disabled roundtable members after active members ([cfee33e2](https://github.com/xzrai/workstep/commit/cfee33e22c640161dcf6be59e785ff948b40364a)).
- fix: preserve roundtable history, improve streaming and remove mobile client ([622a2095](https://github.com/xzrai/workstep/commit/622a2095050fba23f926a1bb80f225c66f29d2b6)).
- Merge remote-tracking branch 'origin/main' ([2c64410c](https://github.com/xzrai/workstep/commit/2c64410c62fb21db35146f1598fa698ae8ca6984)).
- feat: integrate workspace, roundtable and gateway improvements ([a7e821a1](https://github.com/xzrai/workstep/commit/a7e821a18a04157184170e14260841c00e69c7bb)).
- Keep landing styles in the first response on Pages ([2bbaa1ff](https://github.com/xzrai/workstep/commit/2bbaa1ff4b96390e6b0df75108937c0e496d82c8)).
- Optimize homepage delivery and load manual translations on demand ([f5b7da03](https://github.com/xzrai/workstep/commit/f5b7da034b88865266b2900913d787c9b7bd80ac)).
- feat: add admin social account unlinking and refine roundtable experience ([ed3cdbee](https://github.com/xzrai/workstep/commit/ed3cdbee406c70ce1513f54f63ca7984dd045225)).
- Merge branch 'dev' ([bf35954e](https://github.com/xzrai/workstep/commit/bf35954ee150e2352b3b0efd5387f3350be29756)).
- feat: integrate roundtable avatars, social login and localized direct access ([04975477](https://github.com/xzrai/workstep/commit/04975477ecc93e83f49fd81049751ff08a24d1c1)).
- docs(website): unify manual screenshots and remove stray branding ([9ed10f12](https://github.com/xzrai/workstep/commit/9ed10f12f2b38f324c93037ee36cc8af3553f37f)).
- docs: record original v1.0.28 Linux installation acceptance ([6f927ed8](https://github.com/xzrai/workstep/commit/6f927ed8bce81728aa3a957e3f1f35a35b4e807d)).
- test: observe Linux deep-link navigation before wrapper cleanup ([41a857ef](https://github.com/xzrai/workstep/commit/41a857efc6484da8eb8e956c5d9ecdc74e84a4ff)).
- ci: permit Linux acceptance to read unpublished release assets ([062ac2d1](https://github.com/xzrai/workstep/commit/062ac2d15c43e8d95b622ae806db2b00f35a4519)).
- test: verify original Linux AppImage installation and upgrades ([66f6b77f](https://github.com/xzrai/workstep/commit/66f6b77ff00498fe66aa158df3ed0bb6a2bb26ff)).
- ci: allow macOS packaging and cache cleanup to finish ([228ea56e](https://github.com/xzrai/workstep/commit/228ea56e2543b6d64d5b6463f49079ad33d8248a)).
- ci: prepare scratch directories before desktop dependency checks ([d26018e6](https://github.com/xzrai/workstep/commit/d26018e6a411cb284a6c2bb53d4150ae4a0c007a)).
- fix: accept cache-versioned bootstrap assets during image verification ([f7c00ae9](https://github.com/xzrai/workstep/commit/f7c00ae99ff9570120a6ac394efdb578a61cc212)).
<!-- release-commits:end -->

## 1.0.29

### Highlights

- Turn on automatic review in a regular chat to have a selected model check each response against your instructions and request revisions when needed.
- Keep roundtable history attributable after a member is removed, place inactive members after active members, and make streamed messages easier to follow.
- Keep the workbench visible during WebRTC reconnection and show each connection stage, elapsed time, and a retry action if reconnection fails. Zoom in on file and artifact images with a double-click or double-tap.
- Let users unlink their own GitHub or Google account in the gateway. Administrators can manage linked accounts with password verification and safeguards that preserve a sign-in method.
- Load website manual translations on demand and show the homepage styles in the initial response.
- Update the HTML sanitizer used by Mermaid diagrams and rich-text rendering.
- Dismiss the mobile keyboard after sending a chat message, preserve input-method composition on send, and keep existing replies stable while editing a draft.
- Keep Android diagnostic logs available when the workbench page does not respond, and offer the native log viewer if the diagnostics screen does not load.

### Downloads

- Build the desktop installers, Android APK, iOS device app, Web bundles, and server source bundle from the same release tag.
- The Android APK and iOS device app require signing before installation. The legacy mobile client has been retired. The native Android and iOS apps remain available.

<!-- release-commits:start -->
### Commits

- fix: improve mobile chat sending and Android diagnostic fallback ([ba158bd2](https://github.com/xzrai/workstep/commit/ba158bd26db7dda1b70b7284e47c0cb8cb41e68a)).
- fix: streamline releases and update the Web sanitizer ([a6277fb2](https://github.com/xzrai/workstep/commit/a6277fb2f1804f17186f780ff3f9f0c109ed2f26)).
- feat: add chat response review and improve WebRTC reconnect ([9ab3953e](https://github.com/xzrai/workstep/commit/9ab3953ef02da8d5c682fdca9e7ffe35fc1b6fb2)).
- feat: automate unified application releases ([f3d1ec91](https://github.com/xzrai/workstep/commit/f3d1ec912c1d164b754125ff73fac2f2086720f9)).
- fix: sort disabled roundtable members after active members ([cfee33e2](https://github.com/xzrai/workstep/commit/cfee33e22c640161dcf6be59e785ff948b40364a)).
- fix: preserve roundtable history, improve streaming and remove mobile client ([622a2095](https://github.com/xzrai/workstep/commit/622a2095050fba23f926a1bb80f225c66f29d2b6)).
- Merge remote-tracking branch 'origin/main' ([2c64410c](https://github.com/xzrai/workstep/commit/2c64410c62fb21db35146f1598fa698ae8ca6984)).
- feat: integrate workspace, roundtable and gateway improvements ([a7e821a1](https://github.com/xzrai/workstep/commit/a7e821a18a04157184170e14260841c00e69c7bb)).
- Keep landing styles in the first response on Pages ([2bbaa1ff](https://github.com/xzrai/workstep/commit/2bbaa1ff4b96390e6b0df75108937c0e496d82c8)).
- Optimize homepage delivery and load manual translations on demand ([f5b7da03](https://github.com/xzrai/workstep/commit/f5b7da034b88865266b2900913d787c9b7bd80ac)).
- feat: add admin social account unlinking and refine roundtable experience ([ed3cdbee](https://github.com/xzrai/workstep/commit/ed3cdbee406c70ce1513f54f63ca7984dd045225)).
- Merge branch 'dev' ([bf35954e](https://github.com/xzrai/workstep/commit/bf35954ee150e2352b3b0efd5387f3350be29756)).
- feat: integrate roundtable avatars, social login and localized direct access ([04975477](https://github.com/xzrai/workstep/commit/04975477ecc93e83f49fd81049751ff08a24d1c1)).
- docs(website): unify manual screenshots and remove stray branding ([9ed10f12](https://github.com/xzrai/workstep/commit/9ed10f12f2b38f324c93037ee36cc8af3553f37f)).
- docs: record original v1.0.28 Linux installation acceptance ([6f927ed8](https://github.com/xzrai/workstep/commit/6f927ed8bce81728aa3a957e3f1f35a35b4e807d)).
- test: observe Linux deep-link navigation before wrapper cleanup ([41a857ef](https://github.com/xzrai/workstep/commit/41a857efc6484da8eb8e956c5d9ecdc74e84a4ff)).
- ci: permit Linux acceptance to read unpublished release assets ([062ac2d1](https://github.com/xzrai/workstep/commit/062ac2d15c43e8d95b622ae806db2b00f35a4519)).
- test: verify original Linux AppImage installation and upgrades ([66f6b77f](https://github.com/xzrai/workstep/commit/66f6b77ff00498fe66aa158df3ed0bb6a2bb26ff)).
- ci: allow macOS packaging and cache cleanup to finish ([228ea56e](https://github.com/xzrai/workstep/commit/228ea56e2543b6d64d5b6463f49079ad33d8248a)).
- ci: prepare scratch directories before desktop dependency checks ([d26018e6](https://github.com/xzrai/workstep/commit/d26018e6a411cb284a6c2bb53d4150ae4a0c007a)).
- fix: accept cache-versioned bootstrap assets during image verification ([f7c00ae9](https://github.com/xzrai/workstep/commit/f7c00ae99ff9570120a6ac394efdb578a61cc212)).
<!-- release-commits:end -->

## 1.0.28

- Update desktop archive, process-spawning and mobile file-matching dependencies, and verify native header extraction compatibility.
- Preserve current public API routes in diagnostic reports.

- Add roundtable conversations with per-member engine, provider and model selection, ordered replies, history, continuation and plan handoff.
- Improve workflow execution, manual checkpoints, review recovery, stopped-step completion and task history consistency.
- Add draft engine/model verification and refresh native Codex runtime model evidence without substituting catalog defaults.
- Improve direct WebRTC and native mobile connectivity, encrypted transport recovery, heartbeat scheduling and bounded resource transfers.
- Add Android foreground connection preservation and safer WebView resume and reload behavior.
- Improve task and conversation message rendering, history loading, mobile keyboard handling, sidebar groups and artifact previews.
- Add explicit Git force-sync controls while retaining project scope, confirmation and working-tree safeguards.
- Refine provider settings, model pricing, native login, speech playback, diagnostics and localized settings controls.
- Update all supported manual languages and introduce roundtable guidance; retain explicitly recorded screenshot and device-acceptance gaps.
- Publish unsigned desktop installers and an unsigned Android APK. Sign the APK yourself before installation and retain the same signing key for upgrades. Android retains its independent application version.

## 1.0.27

- Add direct WebRTC remote access with connectivity checks, host-key QR pairing, scoped authorization and reconnection status.
- Add Android P2P device pairing, encrypted local pairing-key storage and device-specific page restoration.
- Publish an explicitly unsigned Android APK; sign it yourself before installation. Use the same signing key for subsequent upgrades. Its Android app version remains 1.0.70 (version code 71), independently of this desktop release tag.
- Support editable calendar start and end times with compact mobile date and time controls.
- Add per-step manual-start checkpoints, preserving parallel work, restart recovery and explicit task-level overrides.
- Add shared global task outputs with stable paths, dedicated browsing and existing routing and review safeguards.
- Add nested conversation groups and refine mobile digital-hub navigation and task-detail scrolling.
- Unify multi-engine quota queries and caching, retain the last successful result on transient failures and simplify the composer indicator.
- Add mobile task multi-selection, bulk actions and copying while preserving existing permissions and confirmation requirements.
- Add an image picker to Markdown editing and bulk discard for explicitly selected Git changes.
- Preserve verified Gateway identity across reconnects and keep historical message and task attribution tied to stable actor identities.
- Normalize application-injected prompt boundaries without changing message roles, JSON payloads or model-output protocols.
- Refine step engine, provider, model, review and artifact controls, including mobile numeric input and date selection.
- Add proactive-thinking controls and stop automatic retries after repeated failures without hiding notification delivery errors.
- Refresh desktop, iOS and Android artwork and notification icons from the website source.
- Update all 26 manual languages with the new workflow, remote-access and collaboration controls, including sanitized configuration screenshots and explicit acceptance limits.

## 1.0.26

- Add native calendar access on supported desktop and Android hosts, with explicit permissions and bounded event reads.
- Add Tau and Antigravity engine integrations, native login controls and account quota reporting.
- Add model-aware Antigravity reasoning controls, live-message interruption, plan and subagent events, vision and manual compaction support.
- Refine digital-hub identity setup, conversation boundaries, workflow delegation, follow-up tracking and activity navigation.
- Improve voiceprint settings, speech continuity, voice input and phone-style turn handling.
- Preview workflow proposals before applying changes and preserve explicit step-engine choices.
- Support editing Markdown text alongside image previews and keep streamed task content and historical review messages stable.
- Preserve verified device-owner permissions and Gateway reviewer identity without widening project-scoped access.
- Support coordinator CLI step handoff and retain the runtime environment required by delegated shell execution.
- Improve task-detail scrolling, description editing, digital-hub layout and homepage guidance.
- Strengthen DOM assertions and regression coverage across the workbench and Gateway interface.
- Order completed tasks by their latest execution completion, including subsequent manual review decisions.
- Preserve lifecycle protection for main and active reflection conversations during bulk deletion.

## 1.0.25

- Add privacy-filtered runtime diagnostics and bounded performance recording across the workbench, desktop and Android, with explicit report export and diagnostic attachments.
- Include shared runtime-diagnostics assets in Docker frontend builds and verify isolated daemon and Gateway startup.
- Improve voice capture, wake greetings, speech playback cleanup and native Android audio handling.
- Refine memory classification, preference ownership, reflection summaries and evidence-backed memory-atlas navigation.
- Add face-welcome controls and preserve camera selection and recognition context boundaries.
- Improve native engine-session retention, Codex transport cleanup and OpenCode integration.
- Refine archive-experience generation and keep archive progress, cancellation and evidence access explicit.
- Keep message identifiers and captured prompts accessible while replies are running, and constrain identifier popovers on narrow screens.
- Add enabled/disabled skill filters and simplify the homepage walkthrough and download guidance.
- Align regression tests with current menus, English error contracts and runtime path handling; use one async test runner for Action lifecycle tests.

## 1.0.24

- Expose native engine permission choices and service-tier capabilities from the shared engine catalog, keeping planning controls separate from permission modes.
- Require explicit handoff when changing a conversation or task's provider, rather than silently reusing a session across providers.
- Bound collapsed running-process previews and load complete event details on expansion; prevent an empty execution-config cache from interrupting legacy history hydration.
- Add host-local workflow debugging from a selected draft step with explicit upstream samples, separate debug task history, and existing runtime cancellation and cleanup.
- Keep workflow-debug database queries in the service layer and project executor, with a slow-read health-response regression.
- Add an evidence-backed memory star map, on-demand knowledge details, delegation views and scoped digital-person conversation actions.
- Give delegated work concise, optional titles without replacing execution instructions or renaming existing conversations; reuse authorized initial history without overwriting newer streamed replies.
- Allow delegation queries without project or origin-session filters while preserving explicit filtering and access checks.
- Settle interrupted delegation follow-ups after a successful review when no actionable work or user question remains, and preserve distinct delegation and result timestamps.
- Compact the recurring reflection prompt while retaining evidence, memory-maintenance, affinity and notification boundaries.
- Distinguish assistant execution failures from channel delivery failures, send safe failure notices to the original conversation, and retain the last confirmed failure context for follow-up questions.
- Expand newly created memory summaries independently of complete reflection records, with distinct silent-completion and notification-failure states.
- Synthesize the first speech segment immediately and batch subsequent sentences within a bounded delay, respecting model limits and clearing pending playback on stop, mute or conversation changes.
- Improve voice input, wake-word handling, speech playback and local model management, including explicit download sources, pause, resume and resource cleanup controls.
- Reuse managed desktop resource downloads and preserve platform-specific Android and iOS media and installation behavior.
- Refresh saved provider model selection and keep gateway-managed provider records read-only in the workbench.
- Localize recognized runtime errors while preserving dynamic details and authorization boundaries; align regression fixtures with native permission, workflow, archive and localization contracts without skipping test cases.
- Translate direct-workspace reconnection and authorization errors through the shared browser-language catalog, and make Chinese gateway regression fixtures independent of runner locale.
- Update the user manual in all 26 supported languages with current memory-atlas, delegation, speech, provider and workflow-debug guidance and sanitized screenshots from an isolated demonstration instance.

- Refresh security-affected Python, web and Electron dependencies, synchronize desktop and container exports, and verify packaging glob compatibility. Raise the source-install Python minimum to 3.11.5.
- Fix Codex shutdown callbacks, reader cleanup and approval isolation across shared sessions; keep stale approvals invalid after transport failure.
- Bound model-authored A2UI message counts, collections, nesting, text and total nodes before schema validation; parse pretty-printed JSON once while preserving ordinary interactive content.

## 1.0.23

- Add an optional digital-person workspace with profile documents, voice output, animated presence and workspace insights.
- Improve evidence-based memory extraction, cross-session knowledge search, source verification and conversation scheduling guidance.
- Synchronize packaged desktop runtime dependencies with the frozen daemon lockfile.
- Read an original conversation message by its WorkStep session and message identifiers through the local CLI, preserving project authorization and source attribution.
- Improve digital-person camera controls, captured-image annotations, profile-document rendering and multilingual interface behavior.
- Keep digital-person session queries and chat admission database work in the service layer and project executor; remove storage work from retired implicit task-memory prompts.
- Keep saved-model details above the settings overlay and align behavioral tests with the current memory, notification and interface contracts.
- Detect complete AWS access-key identifiers without treating matching fragments inside longer encoded runtime assets as credentials; retain release payload and full-history checks.

- Add optional decision-model resource management, local or remote service configuration, and an explicitly authenticated local inference proxy; this does not automatically alter workflow decisions.
- Add per-output artifact templates, read-only archived conversation previews, and an HTML prototype editor with a dedicated assistant, version-checked source updates, undo and history controls.
- Fix task admission ownership, queued cancellation, stale review actions, interrupted-run recovery and cleanup; preserve cancellation audit records when waiter cleanup races with persistence.
- Add host-managed MCP and CLI connectors with project availability, session selection, connection diagnostics and explicit tool testing. Browser OAuth is not supported.
- Improve shared composer context chips, image preview copying and downloads, local artifact-directory access, and desktop-authenticated audit visibility through container port forwarding.
- Organize ordinary and channel conversations into project-local groups, with drag-and-drop assignment, group creation, archiving and explicit deletion choices.
- Support selectable local speech models, saved server-address lists on Android and iOS, and configured Gateway entry aliases that preserve the validated entry origin through authentication.
- Carry conversation identifiers through engine execution context instead of injecting scheduling instructions into each user prompt, and refine project-scoped statistics, language access and device-grant precedence.
- Schedule messages in existing local or channel conversations, with one-shot relative delays, idempotent creation and cleanup when a conversation is archived or deleted. Deliver channel results through their original conversation.
- Add optional in-memory directories for DingTalk, WeCom and Feishu bots, with explicit refresh, project-scoped search and unambiguous name/contact selection for notifications. Verify WeCom recipient identities through interactions with the same bot.
- Improve mobile press-and-hold dictation, bounded audio buffering, final-frame flushing and interrupted-recording recovery without automatically sending transcripts.
- Add a Swift/UIKit/WKWebView iPhone and iPad client, native bridge and simulator build checks. Signed IPA distribution, real-device acceptance and background APNs notifications remain unavailable.
- Preserve chat panes and their layout when conversations are removed, select another authorized conversation where possible, and retain retry paths when creating a replacement fails.
- Add shared copyable paths to file and artifact previews, refine mobile navigation and skin-library layout, and retain the creator's display name on scheduled conversation messages.

## 1.0.22

- Add opt-in voice input with on-demand model and runtime downloads, streaming recognition and microphone tests. Recognize Mandarin, Cantonese and English on the connected WorkStep host; insert text into a draft for explicit sending without saving recordings.
- Add native microphone permission handling for desktop and Android while retaining page, origin and project authorization checks.
- Run saved project schedules immediately without consuming their next scheduled occurrence, and retain generated task JSON for inspecting successful and partially failed runs.
- Align engine interactions with the effective permission configuration, improve engine package installation and visibility, and keep project-scoped access checks in place.
- Preserve Gateway administration navigation while switching pages, refresh access after authentication changes, and align system-resource chart tooltips with the full chart width.
- Preserve access to the built-in customization workspace within configured file boundaries, refine file-preview toolbar controls and workflow step configuration, and support Weixin audio delivery through existing file attachments.
- Update voice-input and schedule operation instructions in all website languages. Real-device speech recognition and the remaining manual screenshot gaps are not covered by automated release acceptance.

## 1.0.21

- Add a Weixin channel with QR-code authorization, image delivery and channel configuration controls.
- Support generated image attachments, task retry settings and task management through the local CLI.
- Add reusable Gateway user invitations and project-scoped workspace navigation, with per-project permission checks.
- Improve desktop sandbox configuration synchronization, startup diagnostics and shared searchable controls.
- Restrict filesystem preview access to the configured project directory and improve Android page recovery.
- Navigate between individually authorized projects on the same Gateway device without redeeming another ticket. Keep HTTP requests, WebSocket streams and sidebar actions scoped to each project's current permissions.
- Reuse searchable selection controls across the workspace and Gateway, and standardize navigation links and routine administration dialogs. Keep authentication, CSRF and sensitive-operation verification in place.
- Sync selected host engine configuration directories into a prepared desktop sandbox, with confirmation, backups and source-directory validation. Show compatibility guidance when the running desktop bridge needs a restart or update.
- Add flushed startup-stage diagnostics and retain redacted backend output on startup failure. Improve application-script failure detection and Gateway asset-cache recovery.
- Reorder desktop chat panes by dragging their headers, and distinguish user instructions from review output in task conversations.
- Preserve the required Git credential-handling source module in filtered release payloads while continuing to reject secret candidates in its contents.
- Filter temporary files, non-runtime plans, local configuration, databases and key files from release payloads. Validate first-party content during desktop and image builds and recheck injected desktop files before packaging; stop on secret candidates without printing their values.
- Improve Android failed-page recovery with native retry, cache reload, device-list and diagnostic actions. Summarize known console error signatures without recording arbitrary console content or URL credentials.
- Keep sidebar conversation titles and local directory selection compact, and move skin actions above their preview without changing execution permissions.
- Bundle the editable Interstellar Night skin and its credited local background asset. Seed it at startup without overwriting existing packages or restoring a skin the user removed; keep the default appearance and script settings unchanged.
- Update the appearance manual across all 26 supported languages, refresh real demonstration screenshots, and add a bilingual acceptable-use policy linked from the website and terms.
- Improve compact execution-status overflow using the shared marquee component and simplify the context-compaction indicator.
- Add a per-skin Run skin scripts switch in Appearance settings. Retain its setting across reloads and same-ID package updates; disable failed scripts without resetting the selected appearance. Enabled scripts have the current page's permissions and are not sandboxed.
- Refresh the selected installed skin on startup without overwriting personal font preferences, and allow applying an updated revision with the same skin ID.
- Simplify the skin studio header and creation guidance. Generate a unified skin.json package with theme.js, accepting an empty module when no scripted behavior is needed.
- Add official-site canonical metadata, social-preview cards, crawler files and a prerendered homepage that reuses the real application content while preserving browser interactivity.
- Reclaim mobile composer toolbar space when the send button is hidden, while preserving spacing around visible send and stop controls.
- Preserve mounted Gateway conversations and drafts through temporary connection failures while continuing to reject invalid or revoked sessions. Display business WebSocket round-trip latency using the existing heartbeat.
- Navigate Android notification destinations inside the mounted workspace where possible, retain direct device links and keep ordinary navigation as a fallback. Extend the Android page-load deadline to three minutes.
- Compact mobile message metadata and prompt labels while keeping full dates visible and long execution details horizontally accessible.

## 1.0.18

### Highlights

- Preserve the active project, workflow and conversation when expanding or collapsing sidebar project trees; open a different workflow or conversation only through its own entry.
- Reuse an already-open Android notification destination instead of reloading it, including Gateway device-scoped project links. Include the current project name in the native bridge to match workspace URLs correctly.
- Add a shared message-history page-size setting, with a default of 20 and a supported range of 1–300. Apply the saved value to new history requests without reloading an open conversation.
- Add activity-aware robot avatars, clearer task failure reasons and improved artifact-round navigation. Remove archived or deleted conversations from restored chat panes while preserving failed operations and unrelated sessions.
- Load project catalogs without workflow bodies, fetch selected workflow details on demand, and expose recoverable loading errors instead of treating unavailable definitions as empty workflows. Rename the current workflow from its task-panel title with validation, cancellation and retry.
- Add Gateway company branding, explicit administrator-only application-secret reveal, application enable/disable controls and selected permission revocation. Preserve CSRF checks, audit records, non-cacheable secret responses and a valid login method.
- Improve Gateway same-origin device entry, identity reuse across verified platform address aliases, shared data-connection recovery and bounded static-resource retries. Compress eligible static responses without buffering API event streams or double-compressing proxied assets.
- Allow authorized host workspaces to inspect cached system statistics while continuing to exclude project-scoped and shared visitors. Add an image-only Actions mode that validates service startup and persistence before updating the sandbox image's latest tag.
- Add local-only, one-click problem feedback in Settings. Desktop users can copy redacted diagnostic text, then explicitly preview and copy a screenshot of the current workspace. Browser users can copy bounded frontend diagnostics without reading backend files. Nothing is submitted automatically; screenshots require a separate privacy review.
- Summarize repeated diagnostic errors into a bounded, privacy-filtered report with key stack frames; keep full diagnostic export available. Improve feedback-window recovery and screenshot controls.
- Add a persistent automatic-update-check preference in desktop settings. Turning it off prevents background Release requests; explicit manual checks remain available.
- Preserve coordinator provenance in step instructions, live messages and persisted history while retaining the original initiating user. Improve archive-experience evidence filtering and bounded processing of long histories without writing Memory before confirmation.
- Enforce matching host permissions for engine configuration, stored-secret reveal and provider import; retain explicitly authenticated native workspace access and scoped cleanup of unused local provider credentials.
- Make manual review actionable only after its pending review record and step status are saved together; keep health checks responsive during slow review writes.
- Add workflow mode to ordinary local-project chat: insert the workflow skill reference, review a diagram and confirm before creating and starting work. Resolve same-project task links before opening task details; do not expose the entry in remote or embedded chats.
- Add per-conversation Codex CLI and SDK speed selection. Follow default, Standard, Fast and Ultrafast are forwarded per turn; actual availability depends on the runtime, provider, model and account.
- Add opt-in reuse of successful workflow steps when their accepted artifacts and configuration still match. Explicit reruns and coordinator-directed execution continue to run the selected step again.
- Improve multi-pane chat activation, reload recovery, compact shortcuts, pending-image previews, long-message folding, slash-command filtering and unanswered questions after a stopped reply.
- Reduce mobile chat-history page size while preserving pagination and scroll position. Improve mobile conversation creation, Git diff navigation and narrow-pane role controls.
- Refresh coordinator role boundaries on resumed turns, and retry transient streaming channel delivery failures before completion without changing final-delivery behavior.
- Keep host-scoped role, skin and language management independent of engine-install permission while preserving project-scoped remote restrictions. Improve LAN identity handling and remote-access failure recovery.
- Refresh the website onboarding links, support contact, skin workspace and gateway overview/recovery interfaces.

### Downloads and updates

Installers target Windows x64, macOS Apple Silicon and Intel, and Linux x64. Packages are intentionally unsigned and not notarized; operating-system security prompts remain possible. Daily update checks use published GitHub Releases, not branch pushes or draft releases. Download, installation and restart require an explicit user action; manual GitHub downloads remain available.

Sandbox image: `ghcr.io/xzrai/workstep:v1.0.18` and `latest`, for Linux amd64 and arm64. Desktop packages pin the image digest. Windows hosts require WSL2/Podman; this is not a native Windows container image.

### Validation boundaries

Publication requires passing source CI, Windows installer acceptance and both native macOS DMG acceptance jobs. Automated tests do not establish live-provider speed or execution, real messaging-tenant delivery, operating-system security-prompt behavior, live automatic upgrade/relaunch, or Podman/WSL2 acceptance. Diagnostic redaction is a safeguard, not a guarantee that copied text or screenshots contain no sensitive information. Review both before sharing. Existing manual guidance, translation and screenshot gaps remain recorded; design files under `plans/` are not shipped features. Historical tags and installer assets remain unchanged.

## 1.0.17

### Highlights

- Add explicit, click-to-install desktop updates with download progress, integrity checks and application restart. Keep daily checks against published GitHub Releases and the manual GitHub download option; pushing code or creating a draft does not offer an update.
- Show an update action in the desktop navigation rail and share update state with system settings. Windows NSIS and Linux AppImage use release update metadata; macOS uses an architecture-matched ZIP with SHA-256, bundle identity, version and signature-integrity checks. macOS ad-hoc signatures do not authenticate a Developer ID publisher.
- Localize built-in workflow templates and generated content, preserve existing user assets, and improve conversation role instructions, Codex capacity retries and planning-tool support.
- Add activity heatmaps, improve task step navigation and streamed text/video previews, and open Codex file citations through the shared file preview.
- Allow successful scheduled checks to produce no tasks without inventing work. Improve cancellation and shared gateway connection failure handling.
- Preserve sibling stages waiting for manual review when resuming after another stage is approved; do not execute them again or replace the pending review.
- Improve gateway user-group editing, last-login sorting, account usage and security settings, audit filters, device health details, and session recovery.
- Refresh the website and add localized narrated product introduction videos. Synchronize desktop-update instructions across all 26 website/manual languages.
- Correct release-contract tests to allow refreshing English notes on an existing draft while continuing to reject mutations to published releases.

### Downloads and updates

Installers are available for Windows x64, macOS Apple Silicon and Intel, and Linux x64. Packages are intentionally unsigned and not notarized; operating-system security prompts remain possible. Save edits and finish active work before clicking the update action. macOS updates require a writable installation directory, not a mounted DMG or App Translocation location. Other Linux installation formats retain manual downloads.

Sandbox image: `ghcr.io/xzrai/workstep:v1.0.17` and `latest`, for Linux amd64 and arm64. Desktop packages pin the image digest. Windows hosts require WSL2/Podman; this is not a native Windows container image.

### Validation boundaries

Publication requires passing source CI, Windows installer acceptance and both native macOS DMG acceptance jobs. Source/mock tests do not establish live-provider execution, operating-system security-prompt behavior, live automatic upgrade/relaunch, or Podman/WSL2 validation. Existing manual screenshot and guidance gaps remain explicitly recorded; prototype files under `plans/` are not shipped product features. Historical releases and installer assets remain unchanged.

## 1.0.16

### Highlights

- Clarify task lifecycle states, pending confirmations, waiting, failures, and manual stops. Improve parallel review continuation and protect active tasks from destructive actions.
- Preserve multi-window chat layouts and sizes when navigating away and back within the same page session, isolated by account and device. Browser refresh persistence is not guaranteed.
- Unify Git merge and remote action panels.
- Expand the website and complete user manual to 26 languages, with mobile layout, search, and website RTL improvements. Additional translations still need independent native-language review.
- Refresh the website to match the product's white, gray, and blue interface; retain the product walkthrough, animations, and documentation. Add localized onboarding, pricing, support, and public terms.
- Improve root-filesystem capacity checks after macOS AppleHV sandbox disk expansion.
- Pin optional DeepSeek Harness SDK installation and updates to 0.2.1rc2. Restore persisted sessions explicitly in a new runtime while retaining the Chat Completions provider contract; preserve the original session and report recovery failures instead of silently starting over.
- Retry a newly announced Codex thread from the original prompt when it fails before producing turn content or tool events, without attempting to resume a rollout that does not yet exist.
- Standardize public release notes in English, including historical GitHub Releases and future release generation.

### Downloads and updates

Windows x64 installer, macOS Apple Silicon and Intel DMGs, and Linux x64 AppImage are available from GitHub Releases. Packages are intentionally unsigned and not notarized; operating-system security warnings are expected. Desktop settings check the latest published Release daily and link to GitHub for manual download and installation; there is no automatic installation or restart.

Sandbox image: `ghcr.io/xzrai/workstep:v1.0.16`, published alongside `latest`, for Linux amd64 and arm64. Windows hosts require WSL2/Podman; this is not a native Windows container image. Desktop packages pin the release image's immutable digest.

### Validation boundaries

Release publication requires passing source CI, native Windows installer acceptance, and both macOS DMG acceptance jobs. Automated checks do not replace real authenticated LLM calls, Windows 10/11 or macOS security-prompt checks, Podman/WSL2 sandbox validation, native notifications, external-browser handoff, or clean-machine Linux desktop acceptance. The manual retains 13 registered screenshot gaps and older screenshots awaiting updates. See the release workflow's acceptance reports for artifact-specific evidence.

## 1.0.15

### Highlights

- Open up to four project-chat panes across different projects and sessions, with draggable layouts.
- Align task review-state displays and protect unsaved channel settings.
- Improve engine idle timeouts, local CLI discovery and credential isolation, desktop backend startup waits, and static-resource update recovery.
- Synchronize the website and complete five-language manual, and update the website build toolchain.

### Downloads and validation

Installers: `WorkStep-macos-arm64.dmg`, `WorkStep-macos-x64.dmg`, `WorkStep-windows-x64.exe`, and `WorkStep-linux-x64.AppImage`. Sandbox image: `ghcr.io/xzrai/workstep:v1.0.15`, for Linux amd64/arm64, pinned by digest in desktop packages. Packages are intentionally unsigned and not notarized. Desktop updates link to GitHub for manual installation.

[Source CI](https://github.com/xzrai/workstep/actions/runs/40489324989) and the [release workflow](https://github.com/xzrai/workstep/actions/runs/40495682551) passed. Windows installation, startup, persistence, upgrade, and uninstall acceptance passed 25 checks; Apple Silicon and Intel DMG acceptance passed 7 checks each. Installer hashes match the published checksum file and GitHub asset digests. Evidence is available in the workflow artifacts.

Sandbox image digest: `sha256:66138a8366816d2a63d0d1c7cd8175e020fe7d656388b0b2df8d20302da29048`.

Automation does not cover real Windows 10/11 SmartScreen or macOS Gatekeeper behavior, authenticated provider calls, Podman/WSL2 sandboxes, or live download handoff. The manual retains 13 registered screenshot gaps.

## 1.0.14

### Highlights

- Generate task drafts in batches with the task assistant and create multiple tasks from one schedule.
- Add Feishu/Lark application bots, group notifications, and gateway enterprise identity integration.
- Add Telegram, Discord, and Slack text channels with a dedicated bot configuration panel.
- Expand built-in languages: the application supports Simplified Chinese, Traditional Chinese, English, Japanese, German, French, and Arabic; the website supports Simplified Chinese, English, German, French, and Arabic. Some newly added application translations may still display Chinese, and application RTL layout is not supported.
- Improve task archival preparation, mobile task actions, sandbox storage management, product demonstrations, and the user manual.

### Downloads and validation

Installers: `WorkStep-macos-arm64.dmg`, `WorkStep-macos-x64.dmg`, `WorkStep-windows-x64.exe`, and `WorkStep-linux-x64.AppImage`. Sandbox image: `ghcr.io/xzrai/workstep:v1.0.14`, for Linux amd64/arm64, pinned by digest in desktop packages. Packages are intentionally unsigned and not notarized. Desktop settings check published versions daily and link to GitHub for manual installation; there is no automatic download, installation, or restart.

The release pipeline includes Windows installation/upgrade acceptance and native DMG acceptance for both Mac architectures. Automation does not cover authenticated LLM calls, real Windows 10/11 security warnings, or WSL2/Podman sandboxes. Building the Linux package is not clean-machine Linux desktop acceptance. Telegram, Discord, and Slack interactions use simulated tests; real tenant permissions and messaging remain unverified. Registered manual screenshot gaps remain.

## 0.1.0

Initial early-access release baseline: local projects, visual workflows, multiple LLM engines, task and chat execution, remote project sharing, scheduling, and desktop packaging.
