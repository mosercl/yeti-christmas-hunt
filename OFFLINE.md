# Offline Christmas hunt

The QR destination remains `https://christmas.cruisinwithclint.com/`. The original game files, routes, storage keys, scoring, artwork, and safety instructions are unchanged. `index.html` receives one script tag for `offline.js`; the script adds a small offline status and update control below the game. No installation or home-screen shortcut is required.

## How it works

Open the game successfully online and wait for **Ready for offline play**. The service worker downloads and verifies the complete release (HTML, scripts, styles, clue art, and fonts). It serves that exact release offline, including reloads and links to the kids, teen and adult hunts. Progress stays in the existing browser localStorage. First-time visitors without a connection cannot load the website; browser storage may be cleared or evicted. Read-aloud depends on the phone's available speech voice and may require connectivity for a cloud-based voice. Game sounds use the existing local Web Audio logic.

## Seasonal updates

1. Make the desired clue, theme, or game changes in the repository. Keep the existing QR address unchanged.
2. Run `node tools/update-offline-cache.mjs` using Node.js. This fingerprints every included public asset by its bytes and generates `sw.js` with the release ID. Include `sw.js` and all changed assets in the same commit.
3. Run `node tools/update-offline-cache.mjs --check`. It fails if the checked-in worker doesn't match the files. Run the offline browser tests below. Do not publish with stale or incomplete files.
4. Publish the approved commit together. The next online visit checks for a new worker. It only activates after a complete release is cached and verified. A bad or interrupted update leaves the previous release playable. Visitors can accept the update once ready, or it activates when all hunt tabs close. An update will not force a reload mid-game; accepting it with other hunt tabs open prompts the visitor to close those tabs first.

If a seasonal edit adds images, audio, data files, fonts or other public assets, the generator includes them automatically unless they are hidden, markdown, maps, or in excluded tooling/build folders. Do not place required assets in those excluded locations. External URLs are not made offline automatically; use local assets for gameplay.

The service worker does not change how progress is saved or migrate old progress. If a future season changes the actual clue sequence/answers rather than only design, the game editor should deliberately version its progress keys (and preserve old data if desired). A cache update itself must not erase existing progress.

## Test a local checkout

Run `node tools/update-offline-cache.mjs --check`, then `python tests/test_offline.py` with Python Playwright and Chromium installed (`pip install playwright`; `playwright install chromium`). The test starts a local HTTP server; browsers treat localhost as a secure context for service workers. It uses a disposable browser context and a temporary copy of the website, not the live site or a real player's progress. Test the real deployed HTTPS site with a physical iPhone/Safari and Android/Chrome after approval, using an initial online visit, airplane mode, refresh, all hunts and a later online update. Do not change the production QR sign.

The proposed `Offline hunt checks` workflow runs the manifest validation and both the simulated and actual Chromium tests for pull requests (or a manually started workflow). Require that check before merging seasonal changes; a workflow alone does not prohibit direct pushes. It does not publish or deploy the site. The local simulated test can also be run without dependencies: `node tests/test_offline_simulated.mjs`.

## Optional gameplay analytics

See [ANALYTICS.md](ANALYTICS.md) for the optional private collector and editor handoff. The analytics client and configuration are public cache assets; collector code lives in the excluded tools directory. The collector is disabled until configured. Existing offline play does not depend on it. Run the analytics regression tests as well as the existing offline tests before seasonal publication.
