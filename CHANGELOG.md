# Changelog

## [0.24.4](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.24.3...v0.24.4) (2026-12-08)


### Documentation

* **readme:** name Claude Code in the problem example ([1b45a76](https://github.com/rasagyavatsal/MemoryMesh/commit/1b45a76838082683e2fd94ad0baea31024b0c786))
* **submission:** name Claude Code on the problem slide ([4ec3d5a](https://github.com/rasagyavatsal/MemoryMesh/commit/4ec3d5a189c120e7689dd203db1880e7f3c5fd01))

## [0.24.3](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.24.2...v0.24.3) (2026-12-08)


### Documentation

* **readme:** rewrite for SNH judges with tables, a diagram and known limits ([66d2f2e](https://github.com/rasagyavatsal/MemoryMesh/commit/66d2f2e38d78652cc55379c51218b0ae2b90a4f3))
* **submission:** fill in the Project ID on the title slide ([d4c8405](https://github.com/rasagyavatsal/MemoryMesh/commit/d4c8405d1143becb979bed96d238e41acc7ba0d6))
* **submission:** order the slides by the SNH PPT format ([c33d84b](https://github.com/rasagyavatsal/MemoryMesh/commit/c33d84b2df52628554b7d8d846bbfc1b9889c065))

## [0.24.2](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.24.1...v0.24.2) (2026-12-08)


### Documentation

* **readme:** describe the new demo video and its scripts ([0ff672c](https://github.com/rasagyavatsal/MemoryMesh/commit/0ff672c31c67383fa27a1a183506a4a63f1b131a))
* **readme:** explain how MemoryMesh meets SNH-AI-03 and report live results ([7f434a8](https://github.com/rasagyavatsal/MemoryMesh/commit/7f434a882fb0cc6d86bd1f5355b430dd5e0ac3db))
* **submission:** add answers for the SNH submission form ([4009881](https://github.com/rasagyavatsal/MemoryMesh/commit/400988120c1f8bb2e51cdf6d5f6a39481797ed0e))
* **submission:** add captions to the demo video ([c8f2e00](https://github.com/rasagyavatsal/MemoryMesh/commit/c8f2e006dcfa4a1022034b025dd023732fc0588d))
* **submission:** add the demo video and the script that records it ([f79c34e](https://github.com/rasagyavatsal/MemoryMesh/commit/f79c34e811dace23af7a1ca820f0b60805dc7c7e))
* **submission:** add the SNH'26 slide deck and its builder ([7a223d4](https://github.com/rasagyavatsal/MemoryMesh/commit/7a223d4bcc6b6c38b52aed935b7d88ed88547229))
* **submission:** rebuild the demo video without captions, with a narration script ([13d315d](https://github.com/rasagyavatsal/MemoryMesh/commit/13d315d89691ccac75138bb07bf40f716516a90b))
* **submission:** record and render a real Claude Code session for the demo ([0e71b5f](https://github.com/rasagyavatsal/MemoryMesh/commit/0e71b5fbb448037f0184dc947c425a473da714cf))
* **submission:** rewrite the slides in plain, practical language ([2c5e130](https://github.com/rasagyavatsal/MemoryMesh/commit/2c5e13052dcc632a25360a284eaa62332be8cc53))
* **submission:** skip blank waits when rendering the Claude Code session ([09ea91e](https://github.com/rasagyavatsal/MemoryMesh/commit/09ea91eb750b58923bb47eb6522dee81923f7f08))

## [0.24.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.24.0...v0.24.1) (2026-12-08)


### Bug Fixes

* **db:** keep ops in their target's project and let historical close its target ([9243a29](https://github.com/rasagyavatsal/MemoryMesh/commit/9243a29ac34d997b7a8934c5d508d7199e946f77))
* **db:** never turn a historical or rejected target into a second current value ([df017b1](https://github.com/rasagyavatsal/MemoryMesh/commit/df017b11ce5cd019c97cf3f00738a3ed7634345b))
* **db:** refuse a target_id from another slot ([a1bb61c](https://github.com/rasagyavatsal/MemoryMesh/commit/a1bb61c7fbf8e0b7357b9a4ec9a8efe2cd3d5f03))
* **mcp:** refuse a project name that has no facts and no opened folder ([df450d5](https://github.com/rasagyavatsal/MemoryMesh/commit/df450d53ff135adcf228bf5c5186cd20c19ac425))


### Documentation

* describe exploratory testing with the fixed e2e suite inside it ([699e57f](https://github.com/rasagyavatsal/MemoryMesh/commit/699e57f1753f326ea35e8083c95a51a3f89440ac))
* **e2e:** add the explore skill and describe exploratory runs ([f1b5a76](https://github.com/rasagyavatsal/MemoryMesh/commit/f1b5a76d28f0619c927384deac337179e8321623))

## [0.24.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.23.1...v0.24.0) (2026-12-07)


### Features

* **notes:** tell the user whenever memory saves a fact ([21ce964](https://github.com/rasagyavatsal/MemoryMesh/commit/21ce9645a2f64bd4a2fa64c1ced63fe8c210a47b))

## [0.23.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.23.0...v0.23.1) (2026-12-06)


### Bug Fixes

* **notes:** have Claude say the answer note in the chat ([c29a98c](https://github.com/rasagyavatsal/MemoryMesh/commit/c29a98c830fcf6737ce57c020e4df66946f24f1f))
* **plugin:** show the plugin as MemoryMesh in Claude's UI ([fa2b442](https://github.com/rasagyavatsal/MemoryMesh/commit/fa2b4427bcf3cf462914b6b9da4c05ab1ad92a59))

## [0.23.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.22.0...v0.23.0) (2026-12-06)


### Features

* add a MemoryMesh note under answers ([b228a86](https://github.com/rasagyavatsal/MemoryMesh/commit/b228a868011a9ff4fce3efa5405462f4e3f25c29))
* **conflicts:** spot where an answer disagrees with memory ([d1e3a16](https://github.com/rasagyavatsal/MemoryMesh/commit/d1e3a1623390b7a9aef917ebce1e778e39cd0df0))
* **hooks:** note facts the answer left out ([c2ef93f](https://github.com/rasagyavatsal/MemoryMesh/commit/c2ef93fbae6584718cd7e5a29bb739ed0bba1ca8))
* **hooks:** note under an answer that disagrees with memory ([c06e25f](https://github.com/rasagyavatsal/MemoryMesh/commit/c06e25f796c65aad5179b3a9eaffd0456c0cb614))
* **hooks:** show what was saved from the last exchange ([78193e4](https://github.com/rasagyavatsal/MemoryMesh/commit/78193e483c70e108354001158bd44d6049c273f6))
* **hooks:** tell Claude about the note on the next prompt ([f8978ac](https://github.com/rasagyavatsal/MemoryMesh/commit/f8978ac916d6b265320f7fd277cdf37a6217399a))
* **notes:** show what a change affects under the answer ([2756cec](https://github.com/rasagyavatsal/MemoryMesh/commit/2756cec1f25d2b3c581e4cdca626fb9bdf0cecb4))


### Bug Fixes

* **conflicts:** treat a proposed change as a change, not a disagreement ([26ffc5c](https://github.com/rasagyavatsal/MemoryMesh/commit/26ffc5ca8766b54756ac82097d97c5fa626b82cf))
* **notes:** don't call a fact left out when the answer changes it ([4fd9545](https://github.com/rasagyavatsal/MemoryMesh/commit/4fd9545b94ce08329540eeb73a96df59f2e9f017))


### Documentation

* describe everything the answer note can say ([b0f9bcf](https://github.com/rasagyavatsal/MemoryMesh/commit/b0f9bcfcae96b2860408ead3b84fdd12c91d5265))
* describe the conflict note under answers ([7950355](https://github.com/rasagyavatsal/MemoryMesh/commit/7950355e6e4f744462468691b72d71051779d787))

## [0.22.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.21.1...v0.22.0) (2026-12-06)


### Features

* **dashboard:** drag subject cards and gather links around a click ([e146649](https://github.com/rasagyavatsal/MemoryMesh/commit/e14664953039e2da6fc12d8b5e7e37db1e582577))
* **dashboard:** draw arrows between linked subjects and facts ([6108253](https://github.com/rasagyavatsal/MemoryMesh/commit/6108253f68d57e173645806adc53456d2304e282))
* **dashboard:** make the subject overview a zoomable canvas ([e8d2a2c](https://github.com/rasagyavatsal/MemoryMesh/commit/e8d2a2c06474889d16e261b6634ac73d7b92d078))
* **dashboard:** move to a sidebar layout with one page at a time ([5b360dd](https://github.com/rasagyavatsal/MemoryMesh/commit/5b360dd29cfc01ccf1dedfe2bf735e6274b3e3ec))


### Bug Fixes

* **dashboard:** keep cards clear of a selected subject with no links ([c6a414b](https://github.com/rasagyavatsal/MemoryMesh/commit/c6a414b65b7cd23d38a981c66a816be446858e5c))
* **dashboard:** keep the memory graph legible as facts grow ([a72c373](https://github.com/rasagyavatsal/MemoryMesh/commit/a72c37305b9239c62ea2df4c115a36c76bc8f4c8))
* **dashboard:** place subject cards only by the automatic layout ([99ec13a](https://github.com/rasagyavatsal/MemoryMesh/commit/99ec13ad84ebb3dd92cdc07d2adc31f19096dcad))
* **dashboard:** replace the force-laid graph with subject lanes and link maps ([8ef0374](https://github.com/rasagyavatsal/MemoryMesh/commit/8ef037452fbe90f22caef14c995f9c9f49d4d0c6))
* **dashboard:** say fact, not node, in the empty inspector ([20612fd](https://github.com/rasagyavatsal/MemoryMesh/commit/20612fd24737e2fb74485ae1a89c4c8b34d46d6e))

## [0.21.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.21.0...v0.21.1) (2026-12-06)


### Bug Fixes

* **db:** scrub edges.reason on purge and support MemoryDB context manager ([2168798](https://github.com/rasagyavatsal/MemoryMesh/commit/2168798abb7cc58840d123755dc7092c6761646a))


### Reverts

* restore comments in package source ([750cf77](https://github.com/rasagyavatsal/MemoryMesh/commit/750cf773b963aab83e65bea2696aa8dcea0e909a))
* restore comments in project and workflow config ([d2ef7a1](https://github.com/rasagyavatsal/MemoryMesh/commit/d2ef7a1cd69154b27c36836b105b82699058a9d7))
* restore comments in tests ([5112b72](https://github.com/rasagyavatsal/MemoryMesh/commit/5112b722284a63cadca64cab859f5b9d2be0b33d))


### Documentation

* remove stale eval reports and trim redundant agent prose ([1b7c417](https://github.com/rasagyavatsal/MemoryMesh/commit/1b7c41703118cbaaf52e023f75ae208a49b194ac))

## [0.21.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.20.2...v0.21.0) (2026-12-06)


### Features

* **install:** offer to turn off Claude Code's own auto-memory ([4c74b5b](https://github.com/rasagyavatsal/MemoryMesh/commit/4c74b5b90f6505711a24292036439244a354818b))
* **install:** warn when Claude Code is signed in only with a token that hooks don't get ([4c74b5b](https://github.com/rasagyavatsal/MemoryMesh/commit/4c74b5b90f6505711a24292036439244a354818b))


### Bug Fixes

* **install:** set up Claude Desktop alone when the claude command is missing ([4c74b5b](https://github.com/rasagyavatsal/MemoryMesh/commit/4c74b5b90f6505711a24292036439244a354818b))


### Documentation

* **e2e:** explain how Desktop test chats are cleaned up ([0ab99cb](https://github.com/rasagyavatsal/MemoryMesh/commit/0ab99cbb9fd755ae37de6ebf4ed287c10ee02ff0))

## [0.20.2](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.20.1...v0.20.2) (2026-12-06)


### Bug Fixes

* **curator:** show facts from other projects the text names ([170df32](https://github.com/rasagyavatsal/MemoryMesh/commit/170df32bd737164b39682fd3ded29aab049e4af8))
* **db:** honour a start date given when modifying a fact ([bc03f5c](https://github.com/rasagyavatsal/MemoryMesh/commit/bc03f5ce31615530d12a2362a701485b3cfa39c8))
* **db:** keep updates to a fact in that fact's project ([85a4d15](https://github.com/rasagyavatsal/MemoryMesh/commit/85a4d155d312e6b25e951634cac48cb3f6f4904c))
* **db:** open databases that still have the 0.18 questions table ([44635f9](https://github.com/rasagyavatsal/MemoryMesh/commit/44635f96397aed37403b71c68a51e2af9bce11a2))
* **hooks:** retry a turn when the Stop worker's curator fails ([c1c2667](https://github.com/rasagyavatsal/MemoryMesh/commit/c1c2667c7a6a0962bc487fcfddd6993b9366dc6d))


### Documentation

* describe the real-environment e2e suite ([ff62938](https://github.com/rasagyavatsal/MemoryMesh/commit/ff62938700ed82dfa3fb39ea871ffad912a8961e))
* **e2e:** note email sign-in, test chats and --no-sandbox ([c19bd23](https://github.com/rasagyavatsal/MemoryMesh/commit/c19bd23d46aa4c04ac7dd9a62fbeac5c0bce8a64))

## [0.20.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.20.0...v0.20.1) (2026-12-05)


### Bug Fixes

* **hooks:** prevent curator recursion and cap locked background sync ([4b5134e](https://github.com/rasagyavatsal/MemoryMesh/commit/4b5134e9e7f3a1ee26b99e48459c52dbc656175b))
* **mcp:** fall back to proactive recall and updates when hooks are inactive ([79339c5](https://github.com/rasagyavatsal/MemoryMesh/commit/79339c58d9fea0685fff2635d6652bb9cb830473))
* **plugin:** avoid concurrent uv builds during plugin install ([33a0ac1](https://github.com/rasagyavatsal/MemoryMesh/commit/33a0ac17b8746ee91aeec711e0861b9ae6e9ade4))


### Documentation

* mention Claude Desktop plugin install in README ([f5b7cd0](https://github.com/rasagyavatsal/MemoryMesh/commit/f5b7cd0f27a96ba2eff8e91fe8c4a4a610dc4027))

## [0.20.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.19.0...v0.20.0) (2026-12-05)


### ⚠ BREAKING CHANGES

* **cli:** simplify CLI commands and auto-detect Claude clients in install
* **mcp:** streamline MCP tools and add Claude Desktop mode

### Features

* **plugin:** package MemoryMesh as a Claude Code plugin and marketplace ([20ead6d](https://github.com/rasagyavatsal/MemoryMesh/commit/20ead6d4eb508ef8ecf2dbdfe7d26ffaab143797))


### Documentation

* update README for plugin install and simplified CLI ([cb5ae1d](https://github.com/rasagyavatsal/MemoryMesh/commit/cb5ae1d9450e77a438cf03548c23b4b391af619a))


### Code Refactoring

* **cli:** simplify CLI commands and auto-detect Claude clients in install ([cf2bd2f](https://github.com/rasagyavatsal/MemoryMesh/commit/cf2bd2f46d0eb5b46c9c12d2250201982f440545))
* **mcp:** streamline MCP tools and add Claude Desktop mode ([e7e164a](https://github.com/rasagyavatsal/MemoryMesh/commit/e7e164ac75471d93c9fc7324956c4aa7e82f29fd))

## [0.19.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.18.1...v0.19.0) (2026-12-05)


### ⚠ BREAKING CHANGES

* wire CLI and evals onto agent-first core and drop legacy rule modules

### Features

* **curator:** add agent-driven conflict resolver and fact extractor ([a7ede18](https://github.com/rasagyavatsal/MemoryMesh/commit/a7ede1883480d73853454a7fcf5c42521d2e120b))
* **db:** add bitemporal agent-first memory graph store ([a483310](https://github.com/rasagyavatsal/MemoryMesh/commit/a483310d398580e06adff0faffe3f609b432e34b))
* **hooks:** add automatic recall, session sync, and Stop after-answer updates ([1673b2b](https://github.com/rasagyavatsal/MemoryMesh/commit/1673b2b560fde476d7cf5feefeda5a86d4ecfc94))
* **sync:** add incremental auto-extractor for all ~/.claude sessions ([e07ec65](https://github.com/rasagyavatsal/MemoryMesh/commit/e07ec654f4b71d222969e57c35c7822401ba06b0))
* **ui:** add live interactive web dashboard and SNH demo mode ([4d764ae](https://github.com/rasagyavatsal/MemoryMesh/commit/4d764ae879c64afdac98fe18edd76ba5a2da49bd))


### Bug Fixes

* **ui:** use Cytoscape background-opacity for subject group boxes ([5e6a225](https://github.com/rasagyavatsal/MemoryMesh/commit/5e6a2251e336d1ef3347542b9e1e7e7f979fe961))


### Documentation

* rewrite README in plain prose for the agent-first MemoryMesh ([01a7b76](https://github.com/rasagyavatsal/MemoryMesh/commit/01a7b764c80fdb5107d65fb48e351ea18aad3509))


### Code Refactoring

* wire CLI and evals onto agent-first core and drop legacy rule modules ([06c3f5b](https://github.com/rasagyavatsal/MemoryMesh/commit/06c3f5b6996e0724740762864c775609a005d716))

## [0.18.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.18.0...v0.18.1) (2026-12-05)


### Bug Fixes

* **engine:** give each decision its own default EngineConfig ([12e9a50](https://github.com/rasagyavatsal/MemoryMesh/commit/12e9a5048a53bdd35eeb6bb8a43d76c9e5e79f84))


### Documentation

* drop comments about the FastAPI server MemoryMesh no longer has ([8f46151](https://github.com/rasagyavatsal/MemoryMesh/commit/8f46151362e1d6bbfc0a924a827adcbd21352864))

## [0.18.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.17.0...v0.18.0) (2026-12-05)


### Features

* **install:** have /memorymesh store the lasting facts it finds before showing the graph ([7718d07](https://github.com/rasagyavatsal/MemoryMesh/commit/7718d07fc5e059c8218bd7503f00b1507ba41174))
* **install:** install a /memorymesh skill that catches up on past sessions ([55df4a2](https://github.com/rasagyavatsal/MemoryMesh/commit/55df4a2817c18a9c638df303e7d7d668ad11f906))
* **mcp:** add a session_digest tool that sums up saved Claude Code sessions ([a749230](https://github.com/rasagyavatsal/MemoryMesh/commit/a749230bebca07cbfdeca058e080349440b1c1aa))
* **mcp:** add a show_graph tool that writes and opens the memory's graph page ([ef9eae1](https://github.com/rasagyavatsal/MemoryMesh/commit/ef9eae14632a805f3453838b0d81c1093ef5c0be))
* **sensitive:** replace secrets in free text with a marker ([0b2b53e](https://github.com/rasagyavatsal/MemoryMesh/commit/0b2b53ea9fa472f0e337e991a64a4818d5cfe47e))


### Bug Fixes

* **mcp:** open the /memorymesh graph page in the browser instead of linking it ([468f5e2](https://github.com/rasagyavatsal/MemoryMesh/commit/468f5e281b95d2b0348371f8d3c0aa207092bf86))


### Documentation

* describe the /memorymesh command ([c38d9ef](https://github.com/rasagyavatsal/MemoryMesh/commit/c38d9efc23328db5720c46f0129f700e149653fe))

## [0.17.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.16.1...v0.17.0) (2026-12-05)


### Features

* **viewer:** draw a memory of more than 300 facts one subject at a time ([0e051dc](https://github.com/rasagyavatsal/MemoryMesh/commit/0e051dc881ac727e0af7e172947a2aa5c1e16b02))


### Performance Improvements

* **viewer:** embed each fact's versions once and work out each moment in the page ([1f66c83](https://github.com/rasagyavatsal/MemoryMesh/commit/1f66c8390a9093a9a59fb1c2dbdf749851c2d46b))
* **viewer:** show the newest 1,000 claims of a long decision log ([5f3db3a](https://github.com/rasagyavatsal/MemoryMesh/commit/5f3db3a5e805ff15c08439b65b6c0c9628ee29eb))


### Documentation

* report the viewer page's size and speed with versions embedded once ([f50983c](https://github.com/rasagyavatsal/MemoryMesh/commit/f50983c4a64ca9bf96b735d369eeb4253d0053aa)), closes [#15](https://github.com/rasagyavatsal/MemoryMesh/issues/15)

## [0.16.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.16.0...v0.16.1) (2026-12-05)


### Bug Fixes

* **engine:** keep a retracted value that other sources still back ([e3750f9](https://github.com/rasagyavatsal/MemoryMesh/commit/e3750f98b7f2a20d084eb3a50b6d9defb7cdd099))
* **engine:** settle a dispute when a retraction leaves one value ([786e037](https://github.com/rasagyavatsal/MemoryMesh/commit/786e0371b9ff964f297c26e44ff287a53dc099a2))


### Documentation

* **judge:** tell the judge how a retraction settles a dispute ([5f09ba0](https://github.com/rasagyavatsal/MemoryMesh/commit/5f09ba09f0c77331a605927fb22a56b38bd06c54))
* report the held-out set at 66 of 66 now retractions settle disputes ([e52838d](https://github.com/rasagyavatsal/MemoryMesh/commit/e52838d99089eec99716c4e78b5d0132a83f9a14)), closes [#44](https://github.com/rasagyavatsal/MemoryMesh/issues/44)

## [0.16.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.15.1...v0.16.0) (2026-12-05)


### Features

* **eval:** score the held-out set and let the judge run on it alone ([3b32f63](https://github.com/rasagyavatsal/MemoryMesh/commit/3b32f63d6bff9fe00a8547308fbdce606f6a110a))


### Documentation

* report the held-out set and the Sonnet judge in the README ([f1b8181](https://github.com/rasagyavatsal/MemoryMesh/commit/f1b818179f31abe2d877d9ef143f2d11eeab740d)), closes [#4](https://github.com/rasagyavatsal/MemoryMesh/issues/4)

## [0.15.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.15.0...v0.15.1) (2026-12-05)


### Performance Improvements

* find alias suggestions without reading every fact ([f34f7dd](https://github.com/rasagyavatsal/MemoryMesh/commit/f34f7dd5ffb57de435a1268ea4068a5cd0121e6d))
* **store:** index belief rows by attribute ([c7b4e76](https://github.com/rasagyavatsal/MemoryMesh/commit/c7b4e76d4838f1952ef4ada616f6b4639d66229c))
* **store:** read one slot's rows through the slot index ([6b356b8](https://github.com/rasagyavatsal/MemoryMesh/commit/6b356b89cdff4d6aba4474dff61e7e1af2bd679e))


### Documentation

* point the README's scaling section at the scale benchmark ([3837fd0](https://github.com/rasagyavatsal/MemoryMesh/commit/3837fd0add84b6831e4c94a95da7ec989b309dde)), closes [#3](https://github.com/rasagyavatsal/MemoryMesh/issues/3)

## [0.15.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.14.0...v0.15.0) (2026-12-05)


### Features

* **eval:** report false dispute rate and dispute precision ([e7ee9d3](https://github.com/rasagyavatsal/MemoryMesh/commit/e7ee9d3c74829af1d990e0ea2ec63fd0071eb312))


### Documentation

* report the false dispute rate in the README's eval section ([9cbf111](https://github.com/rasagyavatsal/MemoryMesh/commit/9cbf11123096ed9334679b67c96d459bf2d6faf3)), closes [#6](https://github.com/rasagyavatsal/MemoryMesh/issues/6)

## [0.14.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.13.0...v0.14.0) (2026-12-04)


### Features

* learn source trust from each source's track record ([8592892](https://github.com/rasagyavatsal/MemoryMesh/commit/85928929862cb2ff4a727d94af815fdb046c8ea6)), closes [#13](https://github.com/rasagyavatsal/MemoryMesh/issues/13)
* **viewer:** note beside a source when its trust has drifted ([eb7fa91](https://github.com/rasagyavatsal/MemoryMesh/commit/eb7fa9143ee93e2538f37cac49f7b666e5ddc4e4))


### Documentation

* describe learned source trust in the README ([9aac106](https://github.com/rasagyavatsal/MemoryMesh/commit/9aac106c3eb56dc29100d4c707b5470aadf818ff))
* **judge:** tell the judge that trust is learned outside its decision ([d4c20ee](https://github.com/rasagyavatsal/MemoryMesh/commit/d4c20ee4d4f54dd48c8c78515121a95eabb56800))

## [0.13.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.12.0...v0.13.0) (2026-12-04)


### Features

* **normalize:** tell when two subject names may name the same thing ([ec24595](https://github.com/rasagyavatsal/MemoryMesh/commit/ec24595fbc6e98ba6e055cdde0785908560dbd04))
* **review:** raise subject aliases and attribute names shared across subjects ([5e36c44](https://github.com/rasagyavatsal/MemoryMesh/commit/5e36c446e7e42bc212f600ddb7974b81e00f4fea))
* suggest subject aliases and attribute names other subjects use ([274b231](https://github.com/rasagyavatsal/MemoryMesh/commit/274b23129e8a5769ca07df724cbc7a7f580a59e8)), closes [#12](https://github.com/rasagyavatsal/MemoryMesh/issues/12)


### Documentation

* describe subject and cross-subject alias suggestions in the README ([6f2113b](https://github.com/rasagyavatsal/MemoryMesh/commit/6f2113ba108ab172ffd013c402fae738e10da03c))

## [0.12.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.11.0...v0.12.0) (2026-12-04)


### Features

* **cli:** add a freshness command to show or set attribute windows ([fe68d80](https://github.com/rasagyavatsal/MemoryMesh/commit/fe68d80742931a3b7d3228497d2e70ffb3e4340c))
* **judge:** tell the judge each attribute's freshness window ([9045a45](https://github.com/rasagyavatsal/MemoryMesh/commit/9045a451910e89c9564c4bad5b3205534d23fa32))
* set a freshness window per attribute ([3be7505](https://github.com/rasagyavatsal/MemoryMesh/commit/3be7505dc69dc79fe0cf0664821ce876af6f42e6)), closes [#8](https://github.com/rasagyavatsal/MemoryMesh/issues/8)


### Documentation

* describe per-attribute freshness windows in the README ([a6e5d00](https://github.com/rasagyavatsal/MemoryMesh/commit/a6e5d00a6e44dfd08f65b3297b3c9f739006b621))

## [0.11.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.10.1...v0.11.0) (2026-12-04)


### Features

* compare quantities with units by amount ([2304a0c](https://github.com/rasagyavatsal/MemoryMesh/commit/2304a0c1735b886e8a47b2be94306e206f129ed1))

## [0.10.1](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.10.0...v0.10.1) (2026-12-04)


### Bug Fixes

* don't treat a qualifier as a more specific value ([eb5ef49](https://github.com/rasagyavatsal/MemoryMesh/commit/eb5ef49e493e1b96a7226ebeb132a7e1eb3a3f86)), closes [#11](https://github.com/rasagyavatsal/MemoryMesh/issues/11)

## [0.10.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.9.0...v0.10.0) (2026-12-04)


### Features

* **recall:** list the facts that depend on each result ([5d115ce](https://github.com/rasagyavatsal/MemoryMesh/commit/5d115cebef681a565ecf09eca34f00817633d7fd)), closes [#28](https://github.com/rasagyavatsal/MemoryMesh/issues/28)
* **subject:** list dependents of each fact in describe_subject ([3192b25](https://github.com/rasagyavatsal/MemoryMesh/commit/3192b256345726568e21b08a53f4ca933311e48b))


### Documentation

* say that recall returns dependent facts ([4d032b9](https://github.com/rasagyavatsal/MemoryMesh/commit/4d032b9cef60ad4383add4886db9a4de25443b7d))

## [0.9.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.8.0...v0.9.0) (2026-12-04)


### Features

* **hooks:** cap the memory reminder at 20 per session ([da0f1d6](https://github.com/rasagyavatsal/MemoryMesh/commit/da0f1d6df6848b1da2ce0b7f933c24475503def0))
* **hooks:** leave the memory reminder off messages that state no facts ([dc93621](https://github.com/rasagyavatsal/MemoryMesh/commit/dc936216ca2130455235d767d8af294d8a80bed4)), closes [#27](https://github.com/rasagyavatsal/MemoryMesh/issues/27)


### Documentation

* say when the prompt hook adds its reminder ([cc5e63e](https://github.com/rasagyavatsal/MemoryMesh/commit/cc5e63e28fd81ad628ab4cbdae602944d27d63c1))

## [0.8.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.7.0...v0.8.0) (2026-12-04)


### Features

* **mcp:** add a purge tool for the user's explicit request ([5b32260](https://github.com/rasagyavatsal/MemoryMesh/commit/5b32260ece32dd2e5fc6a659fcb22a52abeb31e6))
* purge a fact's value from memory, history included ([3a38ea6](https://github.com/rasagyavatsal/MemoryMesh/commit/3a38ea6ff5c9f833267ba53fc91de306bae0b8e1)), closes [#26](https://github.com/rasagyavatsal/MemoryMesh/issues/26)
* refuse to remember values and quotes that look like secrets ([1c6e583](https://github.com/rasagyavatsal/MemoryMesh/commit/1c6e583cc8656fae278dadde80c2264252a89619))


### Documentation

* describe secret refusal and the purge command ([4081d17](https://github.com/rasagyavatsal/MemoryMesh/commit/4081d17b78931f1902877335a20edb4a6bf50a76))

## [0.7.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.6.0...v0.7.0) (2026-12-04)


### Features

* **cli:** add a review command for pending housekeeping ([e3b9573](https://github.com/rasagyavatsal/MemoryMesh/commit/e3b9573e1bcd7944d07f15cd12470bea5fc45ac4)), closes [#25](https://github.com/rasagyavatsal/MemoryMesh/issues/25)
* **mcp:** add review and decline_suggestion tools ([cf22287](https://github.com/rasagyavatsal/MemoryMesh/commit/cf22287f0899668b2adc52bab3a449d35ef14963))
* **memory:** gather pending housekeeping into one review list ([6324d7a](https://github.com/rasagyavatsal/MemoryMesh/commit/6324d7a6750965b606b53731061ae3e58873ed13))


### Bug Fixes

* **normalize:** stop suggesting aliases for names alike only in "version" ([f6e25ca](https://github.com/rasagyavatsal/MemoryMesh/commit/f6e25cae835b44745fa0a635fe28a510728c2fa1))


### Documentation

* describe the review command ([b5c9039](https://github.com/rasagyavatsal/MemoryMesh/commit/b5c9039fff8efc1ede623cd1086489a01aa4af8a))

## [0.6.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.5.0...v0.6.0) (2026-12-04)


### Features

* **hook:** start each session with a profile of the facts likely to matter ([d07f169](https://github.com/rasagyavatsal/MemoryMesh/commit/d07f169ece3264e01e7b5eee5209e558d1a57e4a)), closes [#24](https://github.com/rasagyavatsal/MemoryMesh/issues/24)
* **memory:** pick a short profile of the facts most likely to matter ([ed349fc](https://github.com/rasagyavatsal/MemoryMesh/commit/ed349fc4cba2a90ed4c8aa94847a18a4b1d2056b))


### Documentation

* describe the profile a session starts with ([d42813e](https://github.com/rasagyavatsal/MemoryMesh/commit/d42813e4f5d3954e3dfad2aaf556e3d6d5dacce9))

## [0.5.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.4.0...v0.5.0) (2026-12-04)


### ⚠ BREAKING CHANGES

* **recall:** recall results no longer carry beliefs, alternatives, confidence, notes, scheduled changes, score or similarity, and subject and attribute are the names the memory files the fact under.

### Features

* **recall:** search the full-text index and return compact results ([e3fb6a6](https://github.com/rasagyavatsal/MemoryMesh/commit/e3fb6a68c723c0d26ed227db2564bd4ce12ec32b)), closes [#23](https://github.com/rasagyavatsal/MemoryMesh/issues/23)
* **store:** index beliefs with SQLite full-text search ([cb606a9](https://github.com/rasagyavatsal/MemoryMesh/commit/cb606a98bdc2722b933ade31825a2d058deacc79))


### Performance Improvements

* **hook:** find facts a message mentions through the full-text index ([2517f90](https://github.com/rasagyavatsal/MemoryMesh/commit/2517f9002cb229e8df8b12c4045c3559aa336445))


### Documentation

* describe indexed recall and its compact results ([8acf909](https://github.com/rasagyavatsal/MemoryMesh/commit/8acf909b7e7826f54527bebbf964cb8b4a7a5915))

## [0.4.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.3.0...v0.4.0) (2026-12-04)


### Features

* **hook:** suggest storing lasting facts from Bash output ([66fe8fb](https://github.com/rasagyavatsal/MemoryMesh/commit/66fe8fb3f19899e03c4d9512be48dcdfeafd5174))
* **install:** add the tool-output hook for Bash commands ([d752526](https://github.com/rasagyavatsal/MemoryMesh/commit/d752526345a4286c92322184feaef8449dc42e27)), closes [#22](https://github.com/rasagyavatsal/MemoryMesh/issues/22)


### Documentation

* describe the hook that suggests facts from command output ([ed5c752](https://github.com/rasagyavatsal/MemoryMesh/commit/ed5c7521d3f6f8cff3d49c97d702f43ef6e853ea))

## [0.3.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.2.0...v0.3.0) (2026-12-04)


### Features

* mark facts stale when the file they were read from changes ([93f6c32](https://github.com/rasagyavatsal/MemoryMesh/commit/93f6c32b5d2c432c3fbfdacddfb1c786bba792a4)), closes [#20](https://github.com/rasagyavatsal/MemoryMesh/issues/20)
* record how each fact was obtained ([2a9b747](https://github.com/rasagyavatsal/MemoryMesh/commit/2a9b7472e54b2bd74727f11124bb55f8e21d2937)), closes [#21](https://github.com/rasagyavatsal/MemoryMesh/issues/21)
* **viewer:** show how each source's claim was obtained ([3dd3478](https://github.com/rasagyavatsal/MemoryMesh/commit/3dd347850a3ad404177b1d5fe7b8abdb716ade34))


### Documentation

* explain how a fact's origin sets a new source's trust ([0ad1422](https://github.com/rasagyavatsal/MemoryMesh/commit/0ad1422f106cb1df122a50d415cb39b04b334399))
* explain how facts read from a file go stale ([185f859](https://github.com/rasagyavatsal/MemoryMesh/commit/185f859fb2e8b7cbc527a91b40b27ff5717a1f9e))

## [0.2.0](https://github.com/rasagyavatsal/MemoryMesh/compare/v0.1.0...v0.2.0) (2026-12-04)


### ⚠ BREAKING CHANGES

* MEMORYMESH_EMBEDDINGS=voyage is no longer accepted.
* the `claude` extra and ANTHROPIC_API_KEY are no longer used; `extract_facts` takes a `runner` instead of an Anthropic `client`.

### Features

* drop Voyage embeddings so nothing needs an API key ([dace605](https://github.com/rasagyavatsal/MemoryMesh/commit/dace60564652acceb568a1ae89baee896e469a7e))
* read notes with the signed-in Claude Code instead of an API key ([e8049e7](https://github.com/rasagyavatsal/MemoryMesh/commit/e8049e71e35bad825dcbbabdb9966ac0cb253336))


### Documentation

* explain installing a release and how large the viewer page grows ([8c4cc93](https://github.com/rasagyavatsal/MemoryMesh/commit/8c4cc93671a0f84a166e5db9ab78276178082419))
* report how a Claude judge compares with the rules ([ebcbece](https://github.com/rasagyavatsal/MemoryMesh/commit/ebcbece1aee3cecec1e04efdc514eb3f73d83c6e))

## 0.1.0 (2026-12-04)


### ⚠ BREAKING CHANGES

* the FastAPI server and its HTTP API are removed, along with the fastapi and uvicorn dependencies. Adding facts, free-text extraction, resolving questions and resetting the demo from the browser are gone; Claude does these through the MCP tools.

### Features

* add MCP server for agent access ([80c5976](https://github.com/rasagyavatsal/MemoryMesh/commit/80c59760098ff5ae357e9920310b4d8b3d9811e2))
* add memorymesh install to use the personal memory in every project ([f80843f](https://github.com/rasagyavatsal/MemoryMesh/commit/f80843fd8a8b8614edeb1810027af2df3be7058e))
* build Cytoscape into the viewer page so it works offline ([3e86e88](https://github.com/rasagyavatsal/MemoryMesh/commit/3e86e883db67bc6742909e0443c694626b5eafac))
* count copies of one claim as a single source ([677e478](https://github.com/rasagyavatsal/MemoryMesh/commit/677e47838dd15e1df577d3301e48bfb530d2eb72)), closes [#10](https://github.com/rasagyavatsal/MemoryMesh/issues/10)
* decide alias merges with the conflict rules ([14a291a](https://github.com/rasagyavatsal/MemoryMesh/commit/14a291ad28d62bd4559d5a4c894c9f543d8cc44b))
* find facts by meaning in recall when embeddings are configured ([92c39e6](https://github.com/rasagyavatsal/MemoryMesh/commit/92c39e65d0f7b68630e2ef1c6ff5fea849d403d5)), closes [#14](https://github.com/rasagyavatsal/MemoryMesh/issues/14)
* have memorymesh install add the prompt and stop hooks ([2999659](https://github.com/rasagyavatsal/MemoryMesh/commit/299965971c0f6c9f26ff7fd41ce82b782b79dda4))
* keep facts about a project apart from the same names in other projects ([c91c5fd](https://github.com/rasagyavatsal/MemoryMesh/commit/c91c5fd65c48fa248400c59b198b9c0b582ddf58))
* keep one personal memory in the home folder and the demo apart from it ([822af8a](https://github.com/rasagyavatsal/MemoryMesh/commit/822af8a62a29464164ddfcd28be777af29319c7f))
* let MCP tools know the project the agent is working in ([e948d3e](https://github.com/rasagyavatsal/MemoryMesh/commit/e948d3ef584785f13dc974b04904d7d5b8cb0ad0))
* let sources say whether a contradiction is a change or a correction ([ed16681](https://github.com/rasagyavatsal/MemoryMesh/commit/ed16681379f8b9a24d878239ed74cc8e473cf3c0)), closes [#7](https://github.com/rasagyavatsal/MemoryMesh/issues/7)
* refuse to install from a temporary uvx or pipx environment ([55eb3aa](https://github.com/rasagyavatsal/MemoryMesh/commit/55eb3aaa1a607d9e446f58e070143817a0f2dfcb))
* register the MemoryMesh MCP server for Claude Code ([5d00acf](https://github.com/rasagyavatsal/MemoryMesh/commit/5d00acf91bc7d8c0b80caf0b980b4f7116fd6ac6))
* replace the team demo with Maya's story as a freelance developer ([067f3dd](https://github.com/rasagyavatsal/MemoryMesh/commit/067f3dd74b6ac589ebb2fe5b7760c3e6b9497efe))
* show projects and the memory's mode in the web UI ([04229c0](https://github.com/rasagyavatsal/MemoryMesh/commit/04229c017fe1ca5c241b4f90148b9b3c55755cf4))
* show remembered facts on each message and ask Claude to store new ones ([05d4b15](https://github.com/rasagyavatsal/MemoryMesh/commit/05d4b157fe24763a02545182d5c125f05abd44a8))
* show the memory as a self-contained HTML page instead of a local server ([d131452](https://github.com/rasagyavatsal/MemoryMesh/commit/d13145247d0513ee8c69f31f0955cef7cf662109))
* suggest existing attributes when a fact opens a new one ([2f727f5](https://github.com/rasagyavatsal/MemoryMesh/commit/2f727f572f4c7b168475e11e04867036edaa1598))
* support attributes that hold several values at once ([020d5c7](https://github.com/rasagyavatsal/MemoryMesh/commit/020d5c75a0faba01a0f0203c1d85b272ffb8967d)), closes [#9](https://github.com/rasagyavatsal/MemoryMesh/issues/9)
* tell Claude to use the memory on its own, without being asked ([5c41228](https://github.com/rasagyavatsal/MemoryMesh/commit/5c41228f302248137baca287d9ea8f09dbf5aece))


### Bug Fixes

* keep the old value until a scheduled change takes effect ([7a990b5](https://github.com/rasagyavatsal/MemoryMesh/commit/7a990b5f1f299a1b8c70005c91fbb546b5c301f8)), closes [#1](https://github.com/rasagyavatsal/MemoryMesh/issues/1)
* move facts stored under an alias to its canonical name ([db58824](https://github.com/rasagyavatsal/MemoryMesh/commit/db58824edc1466297a3034f3787d9338312c31cb))
* renormalize values moved to another attribute by an alias ([a8c5757](https://github.com/rasagyavatsal/MemoryMesh/commit/a8c5757d2aa103d51941c5ff04543422b2498b46))
* treat a bare valid_from date on the same day as a change ([86484ec](https://github.com/rasagyavatsal/MemoryMesh/commit/86484ecd47d744737bc7fda9b67e84ae3e29a53e))


### Documentation

* compare MemoryMesh with other agent memory systems ([ea446b5](https://github.com/rasagyavatsal/MemoryMesh/commit/ea446b5add20ddd577d7887381b865f09bdcb9e1))
* correct the Mem0 comparison and cite recent papers ([f543bf9](https://github.com/rasagyavatsal/MemoryMesh/commit/f543bf9ca68755d0a6ff96ed9dc0ec2d0c76b5b8))
* describe MemoryMesh as a personal memory and walk through Maya's story ([947e52b](https://github.com/rasagyavatsal/MemoryMesh/commit/947e52bb1ceee3412872a069439f03163ab35c6d))
* describe the new known limitations in the README ([2283643](https://github.com/rasagyavatsal/MemoryMesh/commit/2283643c4d5ddacbf7900091ea045cbea271ca7b))
* describe the viewer as a page with no server ([aae9374](https://github.com/rasagyavatsal/MemoryMesh/commit/aae93743b9790ccde8a2b3efaffae7953965759e))
* describe the web UI as a local viewer, not a server to deploy ([d0ea84b](https://github.com/rasagyavatsal/MemoryMesh/commit/d0ea84b93b5c671ea4411ddd66e49424394af823))
* describe what the agent's model reads for the rules ([28a4cba](https://github.com/rasagyavatsal/MemoryMesh/commit/28a4cba0db6a8539e6de57071722efb09cf146cd))
* disclose AI-assisted development in README ([9259528](https://github.com/rasagyavatsal/MemoryMesh/commit/92595282c6ca904711941f82cc72e0c8bea7fcbf))
* explain how to use MemoryMesh from an agent ([5514510](https://github.com/rasagyavatsal/MemoryMesh/commit/5514510534c2909ae1b039f0164ad92b814013ff))
* explain that Claude remembers and recalls without being asked ([9c2c563](https://github.com/rasagyavatsal/MemoryMesh/commit/9c2c563a92ac507f17a7cde4a9e8ed3543fcf369))
* explain the alias suggestion in the README ([2ea7260](https://github.com/rasagyavatsal/MemoryMesh/commit/2ea72600ebca1aba7ecba2b9c05ac54d78afe6a1))
* install with uv tool install from GitHub ([51f43b5](https://github.com/rasagyavatsal/MemoryMesh/commit/51f43b5e195a48a33c1eb1aa614200ec0a8ca9b0))
* rewrite README as short plain prose ([d2f4e09](https://github.com/rasagyavatsal/MemoryMesh/commit/d2f4e0936e10db376e91ca5958d73134b48f1628))
* say how releases are made ([95a0b6a](https://github.com/rasagyavatsal/MemoryMesh/commit/95a0b6ac3172efddd65dedb03e9657b022c20e39))
* say that confirmed aliases go through the conflict rules ([b76c777](https://github.com/rasagyavatsal/MemoryMesh/commit/b76c777023d8d348a20c997d6462570cf3e0ee4d))
* say the viewer page needs no network ([75a3264](https://github.com/rasagyavatsal/MemoryMesh/commit/75a3264ada76958a214031222ad11bd4c5329650))
* update eval numbers and limitations in README ([26ad92d](https://github.com/rasagyavatsal/MemoryMesh/commit/26ad92d63035486f24cc960984ce3a7a8ca1c37c))
