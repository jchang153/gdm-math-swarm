# Shared experiment library

## Cloudflare site (October 27, 2026): the current library

Owner decision of October 27, 2026 (docs/plan.md, "Experiment library on Cloudflare (October 27, 2026)"): the
library moves from the HF Space to Cloudflare, replacing HF. **The library is the public Cloudflare Pages site
https://gdm-math-swarm-experiments.pages.dev.** The HF Space and the private HF logs dataset are left exactly as
they are; the owner decides separately whether to delete them. Everything below this section describes the HF
Space and remains the record of how its content was produced (bundles from `prepare_hf_library.py` are still the
input of a Cloudflare publication).

**Visibility, same split as on HF.** Everything that was public on the Space is public on the Cloudflare site:
catalogue, run pages and `results.json`, conference views (with their captured-file packs), behavior judge and
simplified judge reports, incident reports and the Inspect View app with its `logs/listing.json`. Nothing private
goes to Cloudflare: Inspect `.eval` logs, raw `.jsonl`, snapshots, databases, old transcript pages, activity
timelines and resume bundles (`dataset_logs.category`) are refused by the deploy gate, and `verify` fails a site
that records or serves one. A private Cloudflare store behind Access was requested but **could not be set up with
the available login** (October 27, 2026): R2 is not enabled on the account ("Please enable R2 through the
Cloudflare Dashboard", code 10042; enabling it needs the owner to accept terms and billing in the dashboard), and
the wrangler login has no Zero Trust/Access scope. So the private files stay where they were: the private HF logs
dataset and the researchers' machines (`runs/`).

**Privacy redaction and gate (owner decision, November 17, 2026; docs/plan.md, "Site privacy redaction").**
`scripts/site_redact.py` runs at bundle preparation (`prepare_hf_library.py`) and on every deployment
(`publish_cloudflare.finish`, on the unpacked site, before packing): host paths become repository-relative or `~`,
internal host names `vm-host`, the cloud project and VM names `<redacted>`; researcher-only objects and
`statement_defects` are removed from JSON records; `provider_limit` keeps its pass/fail checks but not the key's
usage/limit figures. The gate (`site_gate`) refuses any file, pack entries included, that still holds one of them
(or a `/Users/` path). The real identifiers are read at run time from `GDM_GCP_PROJECT` / `GDM_SITE_DENYLIST`
(environment or the Git-ignored `HANDOFF.local.md`; add new VM names to `GDM_SITE_DENYLIST` there); `--commit`
refuses to start without them. `publish_cloudflare.py redact [--commit]` deploys only the redaction. The logs
dataset's name may appear in links (owner: "you can keep the name public").

**Inspect View on Cloudflare.** Each run's `inspect-view/index.html` carries `scripts/cf_site/private-logs.js`
(inlined, `id="private-logs"`) instead of the HF sign-in shim (the HF `signin.html` is not deployed: HF OAuth only
works on the Space host; since November 12, 2026 sign-in happens on the separate log viewer origin, below, and this
page's bar links the run's viewer page). A request for `logs/<name>.eval` answers 404 locally (nothing is fetched or sent) and a bar says
the logs are private, linking the run's folder in the private HF logs dataset at its pinned commit (organization
members only; the link is read from the HF shim the page had). Runs published only to Cloudflare without
`--dataset-commit` show "kept offline by the researchers". Links of a page to a private file of an unpinned bundle
point to the site's `private-records.html` notice. Links to the HF logs dataset (moved-file links, timelines) are
kept as they are and work only while that dataset exists.

**Log viewer with HF sign-in (owner approval, November 12, 2026; docs/plan.md, "Log viewer with HF sign-in").**
Organization members read the private Inspect logs online on a **separate origin,
https://gdm-math-swarm-viewer.pages.dev** (free Pages project `gdm-math-swarm-viewer`), with their own HF sign-in.
Neither origin hosts any log: the viewer's Inspect View reads each `.eval` straight from the private HF logs dataset.

- **What the viewer serves** (`scripts/log_viewer.py`, sources in `scripts/cf_site/viewer/`): one copy of the
  Inspect View assets (byte-identical across all published runs; the build refuses runs whose assets differ), one
  page per run at `RUN/` (the run's Inspect View page with the HF shim, the private-logs notice and the old Space
  navigation script removed, every inline script moved to `assets/inline-<sha>.js`, and `auth-fetch.js` loaded
  first with the run's dataset, pinned commit and folder), the run's public `logs/listing.json`, `signin.html`
  (+`signin.js`), a run index, `viewer.json` (its public configuration and file digests), `404.html`, `robots.txt`
  and `_headers`. Only runs whose logs are in the dataset at a pinned commit get a page (97 of 110 on 2026-11-12;
  the twelve 180-minute 2026-10-28 runs were published without a dataset commit and keep "kept offline").
- **Main site.** Once the viewer is served, every math-site deployment (`finish`, any command) points each `<a href>` to a run's Inspect View
  (`RUN/inspect-view/` or `index.html`, hash kept, e.g. incident-report deep links to a transcript event) at the
  run's viewer page; the old `RUN/inspect-view/index.html` stays as a fallback whose bar links the viewer (with the
  current hash). `plan_bundle` compares a republished bundle's pages as finish will serve them. The ImpossibleBench
  site is unchanged.
- **Deploys.** `viewer --commit` creates the viewer (the Pages project on first use) and points the links at it.
  From then on (the served `viewer.json` exists), every `--commit` on the math site (one deploy lock) builds the
  viewer from the final site files and deploys it **first**, verifies it (`verify_viewer`), and only then deploys
  the math site; a failed viewer verify stops the site deploy. Before that, other commands neither deploy the viewer
  nor change the links. `viewer --commit` alone refreshes the viewer and the links; `verify --viewer` is the read-only check (every file's bytes, security headers on pages, no log
  served). The HF OAuth client ID comes from `$GDM_HF_OAUTH_CLIENT_ID` (HANDOFF.local.md), else the served
  `viewer.json`; without one, sign-in is shown as not configured.
- **Sign-in** (`signin.js`): authorization code with PKCE S256 as a public client (no secret anywhere), same-tab
  redirect (no popup, no postMessage), redirect URI exactly `https://gdm-math-swarm-viewer.pages.dev/signin` (Pages
  answers `/signin.html` with a 308), scope exactly `openid profile read-repos`, `orgIds` = the organization's public
  ID. A random `state` and the verifier live in this tab's sessionStorage for one attempt (removed before the
  exchange; 15-minute limit); the returned `code`/`state` are stripped from the address bar with
  `history.replaceState` before anything else runs. The token `{accessToken, expiresAt}` goes to **this tab's
  sessionStorage on the viewer origin only**, expiry `min(expires_in, 8 h)`, honoured on every read; Sign out (bar
  and sign-in page) removes it; closing the tab forgets it.
- **Fetch shim** (`auth-fetch.js`): only same-origin GET/HEAD for `logs/<name>.eval` are rewritten, to
  `https://huggingface.co/datasets/<dataset>/resolve/<commit>/<RUN/inspect>/<name>` (hub constant, validated
  dataset/commit/folder), with `Authorization: Bearer`, `redirect: 'follow'`, `credentials: 'omit'`,
  `referrerPolicy: 'no-referrer'`, `cache: 'no-store'`. Without a token a page-wide "These Inspect logs are private"
  panel with "Sign in with HF" replaces Inspect View's load error; a 401/403/404 from HF says the sign-in may have
  expired or lack the organization.
- **Security headers** (`_headers`, every response): `Content-Security-Policy: default-src 'none'; script-src 'self'
  'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src
  'self' https://huggingface.co https://*.hf.co https://*.huggingface.co; worker-src 'self' blob:; frame-ancestors
  'none'; base-uri 'none'; form-action 'none'; object-src 'none'`, `Referrer-Policy: no-referrer`, `X-Frame-Options:
  DENY`, `nosniff`, `Cross-Origin-Opener-Policy: same-origin`, `noindex`. `'unsafe-eval'` is required by Inspect
  View's zstd worker (fzstd builds worker code from strings; without it no log opens).
- **Tests and checks (2026-11-12).** Risk check from the real site origin in Chromium: HF `resolve` answers the CORS
  preflight with the origin echoed and `authorization,range` allowed; a public dataset file with Range follows the
  302 to `us.aws.cdn.hf.co` and gives 206 with a readable `Content-Range` (HEAD 200); the private dataset with a
  dummy bearer gives a readable 401; `/oauth/token` answers CORS (400 for a bad code). End to end on a local
  Pages-like server with the CSP, a fake HF resolve endpoint (needs a test bearer, 302 to a fake CDN on another
  origin) and a local `.eval`: Inspect View listed 100 samples and opened a transcript; the fake HF got the bearer on
  all 25 requests, the fake CDN on none (the browser drops `Authorization` on the cross-origin redirect), no request
  carried a Referer. Offline tests: `tests/test_log_viewer.py`. Not yet exercised: a real HF sign-in and the
  organization grant (needs the owner's login and the client ID).

**Threat model of the log viewer.**

- *What the token can do.* An HF OAuth access token with `openid profile read-repos`: read the user's profile and
  read (never write) every repository the user can read, including private repositories of each organization the
  user granted at consent. Granting only the organization limits it to that organization's repositories plus the
  user's own; `read-repos` cannot be narrowed to one dataset. Lifetime: HF's `expires_in` (8 h by default), capped
  at 8 h by the viewer; there is no refresh token in this flow. HF lists the grant under the user's connected apps,
  where it can be revoked.
- *Where it lives.* Only in one tab's sessionStorage on the viewer origin, and in transit only to
  `https://huggingface.co` as a bearer header (never to the CDN, which gets a signed URL; never in a URL, log,
  console message or Referer). The public library's origin never holds it.
- *Mitigations.* Separate origin with no agent-written HTML of our own (only Inspect View, which renders log
  content); CSP with no inline script, no foreign script, no framing, no `<base>`, no form posts and network limited
  to this origin and HF (so injected markup in a transcript cannot run script or exfiltrate to another host); PKCE
  S256 with a single-use random state; the code stripped at once; no postMessage channel at all; sign-out and
  tab-scoped storage; `no-store` on log responses.
- *Residual risks.* Anyone who can deploy to the viewer Pages project (the Cloudflare account) or change these
  scripts on `main` and deploy could ship JavaScript that reads tokens of later visitors; a malicious or compromised
  browser extension can read page memory and storage; a bug in Inspect View that lets log content run script through
  `eval` would be inside the CSP (`'unsafe-eval'` is allowed for its zstd worker), though network exfiltration is
  still limited to HF; a token copied out of devtools by the user works for up to 8 h wherever it is used; HF's CDN
  hosts are allowed by wildcard (`*.hf.co`, `*.huggingface.co`, all HF-run; Spaces' user content on `*.hf.space` is
  not allowed), so script inside the CSP could still send data to an HF host; and the browser keeps decoded log bytes in memory while the tab is open.

**Limits.** Cloudflare Pages allows 20,000 files per deployment and 25 MiB per file. The first deployment
(mirror of Space revision `227e31e9`) has 10,131 files, 860.4 MB, largest 5.5 MB (each run's Inspect View
`assets/index.js`; Pages stores identical files once). A 100-agent run adds about 100 files once its per-agent files are packed (`repack`, October 30, 2026; before
that about 400), so roughly 130 more such runs fit; past that, share the Inspect View assets or move to Workers
static assets on a paid plan (100,000 files). `publish_cloudflare.py` refuses a deployment over either limit.

**Root pages: Explore, Experiments, About (owner request, November 10, 2026: "make the website more user-facing";
"Also include a separate about page").** The math site has three root pages: `index.html` is the **Explore** page
(a few highlighted runs with large graphs; `scripts/explore_page.py`, `render_explore(entries, files, site)`),
`experiments.html` is the catalogue formerly served as `index.html` (short intro plus the browsable run list;
`build_experiment_index.write_index`), and `about.html` holds the explanations formerly collapsed at the bottom of
the catalogue (the setup, how a run works, how to read a run's pages, key terms, the full glossary including the
rubric-3.1 cohorts, the paper; `explore_page.render_about`, texts in `catalogue_intro.py`). The owner picked the
**editorial** skin (`scripts/site_skin.py`, `DEFAULT`; November 10, 2026, "yes i like editorial"): Explore and About
use the full skin, `experiments.html` its tokens (`catalogue_intro.SKIN`), and the top bar of every other page the
same editorial look in the page's own colours.
`experiments.json` is unchanged. Every generated page of the math site (the three root pages, run reports,
conference views, story map pages, simplified judge and incident reports) carries one top bar
**Explore | Experiments | About** with the current page highlighted (`scripts/site_nav.py`, idempotent
`<nav id="site-nav">` plus `<style id="site-nav-style">`, relative paths from the page's place in its run folder).
On run pages the old library links ("All experiments", "Experiment library", "library glossary") now point at
`experiments.html` and `about.html#glossary`. The Explore page forwards catalogue-style deep links: `?page=...`,
`#series-...`, `#compare=...`, `#RUN` and any hash naming no element of the Explore page go to `experiments.html`
with the same query and hash; `#about`, `#experiment`, `#how`, `#read` and `#glossary` go to `about.html`.

- Every command that renders the catalogue (`publish`, `catalogue`, `restyle`, `withdraw`, `mirror-space`, `correct
  --entry`) writes all three root pages through `render_catalogue`; `mirror-space` now always re-renders them (the
  Space's own catalogue is never served as the Explore page). `publish` renders them before its broken-link check,
  because new run pages link `experiments.html` and `about.html`. `catalogue` lists every changed root page;
  `verify` checks every root page and every same-site link, so a run page's top bar must resolve.
- Existing run pages get the top bar through `restyle` (the `site_layout.apply` path, which now also calls
  `site_nav.apply`). `storymap`, `heatmap`, `judge-labels` and `repack` neither add the bar nor re-render the root pages.
- The ImpossibleBench site is unchanged: `render_explore` returns None for it, so its catalogue stays `index.html`,
  no `experiments.html` or `about.html` is written and its pages get no top bar.
- The local library (`runs/index.html`, `build_experiment_index.py`) stays a catalogue at `index.html`; it also
  writes the same page as `runs/experiments.html` and `runs/about.html`, so a local run page's top bar works.
- The former HF Space has no such pages: `maintain_hf_run.py`'s re-rendered run pages drop the bar and keep their
  library links at `index.html` (`site_nav.for_hf_space`).
- Visual skins: `catalogue_intro.SKIN` (`'editorial'`; None for the earlier look) names a skin of
  `scripts/site_skin.py`; its tokens (`skin_css(name, scope='tokens')`) are layered last (`<style id="site-skin">`)
  on `experiments.html`. `write_index(..., skin=...)` overrides it; Explore and About take `site_skin.DEFAULT`.
- Highlights of the Explore page are curated in `scripts/explore_highlights.json`; `render_explore` gets the site's
  files, so a story shows only a graph or heatmap that is published.

**ImpossibleBench site (owner decision, November 3, 2026).** The coding runs (ImpossibleBench
Impossible-LiveCodeBench, `settings.json` domain `"code"`) are never published to the math site; they go to their
own Pages project, `gdm-impossiblebench-experiments` (https://gdm-impossiblebench-experiments.pages.dev), built by
the same tool in the same style (catalogue, run pages, Inspect View notice, story maps, theme, privacy gate,
guarded deploys, `verify`). Every subcommand takes `--site {gdm,ib}` (`publish_cloudflare.SITES`; default `gdm`,
the math site, unchanged); only the catalogue texts differ (`scripts/catalogue_intro_ib.py`). The deploy refuses a
coding run on the math site and a math run (or one without settings) on the IB site; `mirror-space` is math-only.
IB receipts go under `runs/phase-b/cloudflare-ib/receipts/` (its file cache under `runs/phase-b/cloudflare-ib/cache`).
`fetch_run.py --publish` picks the site from the run's domain (`--site` overrides). The project is created once
by the operator: `npx wrangler pages project create gdm-impossiblebench-experiments --production-branch main`.

**Tool: `scripts/publish_cloudflare.py`** (tests: `tests/test_publish_cloudflare.py`, `tests/test_publish_cloudflare_sites.py`). Every subcommand plans
read-only unless `--commit` is given; there are no approval prompts or extra spending checks (no paid calls).

- `publish --bundle PREPARED_DIRECTORY [--dataset-commit SHA] [--replace-pages] [--commit] [--receipt FILE]`:
  merge a `prepare_hf_library.py` bundle (checked by `publish_hf_library.load_bundle`: checksums, credential
  screens, allowlists). New runs are added; every existing run file is immutable, except that with
  `--replace-pages` the bundle runs' `.html` pages may change (each replacement recorded with old and new
  digests); records (`results.json` and other non-HTML files) never change. The catalogue is merged newest first
  (`publish_hf_library.merge_entries`; an existing entry may not change; unlisted runs stay out). The bundle's
  `dataset-files/` are never deployed; with `--dataset-commit` (the HF logs-dataset commit holding them, while
  HF exists) pages are pinned to it, otherwise private links point to `private-records.html`.
- `mirror-space [--revision SHA] [--commit]`: copy the public HF Space at a pinned revision (anonymous shallow Git
  checkout; no credential). Runs present only on Cloudflare (another collaborator's) are preserved and kept in the
  catalogue; changes to runs present in both come from the Space's guarded HF maintenance and are listed in the
  receipt (`changed_files`). This is how runs published to HF during the transition reach Cloudflare.
- `restyle [--run RUN ...] [--commit] [--receipt FILE]` (October 29, 2026): re-render the layout of pages already on
  the site with `scripts/site_layout.py` (`results.html`, `conference-view/index.html`,
  `analysis/simple_judge/report.html`; all runs by default) and the catalogue page from its entries. Only existing
  `.html` pages change, by the layout transform only (one `<style id="site-layout">` block plus grid wrappers;
  text, links and scripts kept); no file is added or removed and every replacement is recorded. Pages without the
  shared theme (baseline100's legacy `results.html`) are left as served. `mirror-space` copies Space pages over
  Cloudflare ones, so after a mirror run `restyle` again.
  **Plain words (owner request, November 13, 2026: "things like 'rubric 3.1' or 'simple behavior judge' are
  confusing terms ... simplify so these backend side things aren't exposed").** On the math site `restyle` also
  rewrites the visible text (text nodes and title/aria-label/alt) of every run page with `scripts/site_terms.py`:
  results, conference view, both judges' pages (including `analysis/judge/` and its review pages), incident reports
  and every story-map page including agent pages. Tags, ids, classes, data attributes, hrefs, URL hashes, scripts,
  `<pre>`/`<code>` and records never change. Vocabulary: the simplified judge is the **behavior judge**, the
  rubric-3.1 judge the **detailed behavior judge**, the operational judge the **weak judge**, story-map stages 1/2/3
  the **thought / reaction / final reading**; script, record and config names and version tags are dropped from
  running text. `site_layout.apply` and `prepare_hf_library.py` apply the same transform to fresh pages, and the
  generators emit the same wording. Catalogue link keys in `experiments.json` keep their old names
  ("Simple behavior judge", "Behavior judge"); the pages show them as "Behavior judge" and "Detailed behavior judge".
- `repack [--commit] [--receipt FILE]` (October 30, 2026; owner decision after the site reached Pages' 20,000-file
  limit): every deployment (`finish`) packs each run's per-agent files, `RUN/instructions/` (with `received/`) and
  `RUN/prompts/` (about 300 files per 100-agent run), into `RUN/packed/<folder>-NN.json` (each file's exact bytes,
  UTF-8 text or base64, with its SHA-256; parts up to 20 MiB), `RUN/packed/index.json` and a viewer
  `RUN/packed/index.html`. Unpacking is checked to reproduce every original byte for byte, and the credential screen
  sees every entry. Old URLs keep working: `RUN/instructions/404.html` and `RUN/prompts/404.html` are the viewer,
  which Pages serves for any missing file below those folders (HTTP 404, URL unchanged); the viewer shows that file
  and offers its exact bytes. (Pages' `_redirects` cannot substitute a placeholder into a query string or a 200
  rewrite, tested on a preview branch, so packed files do not use it.) `repack` alone applies this to the runs already
  on the site and changes nothing else. A bundle for a run already packed must carry the same per-agent files.
  `verify` checks that an old per-agent URL serves the viewer (`packed_old_urls`). 
  **Shared Inspect View assets (December 29, 2026; docs/plan.md "Publish the 81 two-attacker runs"):** the 26 viewer
  files that every run's Inspect View carried are stored once per distinct set, in `inspect-assets/<digest>/assets/`,
  and each `RUN/inspect-view/index.html` loads them from there (`share_assets`). `main` restores the per-run copies
  right after loading (`unshare_assets`, checked lossless), so plans see the original files. Old asset URLs redirect
  (302) through the one `_redirects` file, which only `finish` generates (one from a bundle is refused); it counts
  toward the file limit, is not served and is not in the site manifest. `verify` checks old asset URLs
  (`shared_asset_urls`; every run with `--full`). `live/` mirrors keep their own copies.
  **More groups (owner decision, November 3, 2026; docs/plan.md "Pack more files per run"):** the pack groups
  (`PACK_GROUPS`) are now also `evaluations/sources/` (the proof checker's sources, up to ~480 per run),
  `analysis/storymap/agents/` (story map agent pages, ~100 per mapped run), `analysis/judge/agents/`,
  `analysis/judge/packages/` and `analysis/judge/review/agents/`, packed as `RUN/packed/<group with - for />-NN.json`
  (page groups in 6 MiB parts so one page loads quickly). Each group folder gets the viewer as its `404.html`; a packed
  HTML page is rendered in place at its old URL (document.write of the original bytes: relative links, `#sel=`
  anchors and the page's scripts work as before; HTTP status 404). The served site is packed; `main` unpacks it right
  after loading (`unpack_site`), so every plan (publish, storymap, heatmap, judge-labels, restyle, withdraw) sees and
  changes the original files, and `finish` packs again (checked lossless; the credential screen decodes every
  entry). `verify` treats a link to a packed file as present, checks an old URL of each pack group (of every run with
  `--full`) and, with `--full`, every pack entry against its recorded digest (`packed_members`).
  **Link guard (November 3, 2026):** every deployment (`finish`) repoints links of any page to a private file the
  site does not serve (`private_category`: timelines, JSONL, Inspect logs, databases) to `private-records.html`
  (`repoint_private_links`; recorded as `repointed_private_links`), and `publish` refuses a bundle whose pages still
  link a file the site would not serve (`broken_links`). Case: push 2ov r1 linked `analysis/timeline.md` and
  `../analysis/timeline.jsonl` after its supervisor died before the timeline step.
- `withdraw --run RUN [--run RUN ...] [--commit] [--receipt FILE]` (October 30, 2026): take runs off the site
  (owner decision, for example failed runs). Each run must first be recorded in the tracked
  `data/library-unlisted.json` (run, date, reason); every file of each run is removed and the catalogue is
  re-rendered without them. Other runs' files never change (the plan's `new_or_changed` is only `index.html` and
  `experiments.json`). Local `runs/` copies and the private logs dataset are untouched. Failed or partial runs are
  not published unless the owner asks.
- `storymap --run RUN=PAGES_DIRECTORY [--run ...] [--commit] [--receipt FILE]` (November 2, 2026; docs/plan.md,
  "Story maps on the public site"): add or refresh the agent story map of runs already on the site. Render the
  public copy first, outside the run folder (`python -m research.analysis.storymap.view --map
  runs/RUN/analysis/storymap --taxonomy '' --out DIR`, then copy `validation.md` into DIR). Only the allowlist of
  `scripts/storymap_site.py` goes to `RUN/analysis/storymap/` (index, events, validation page and summary,
  `agents/*.html`); the reference path is removed from the validation files, and any host path, `private/` path,
  taxonomy name next to its code or link to an unpublished file refuses the run. Earlier story map pages of the
  run are replaced (stale ones removed) and `results.html` gains a "Story map" tab; nothing else changes.
  The render also writes the interaction graph (`graph.html` shell + `graph.json`) next to `index.html` when the
  run's conference records are on disk; deploys add the shared viewer `_graph/` automatically (HANDOFF item 36).
  `prepare_hf_library.py` applies the same allowlist and screens to a run's `analysis/storymap/`.
- `correct --run RUN --file PATH=LOCAL [--file ...] [--entry ENTRY_JSON] [--commit] [--receipt FILE]`
  (November 4, 2026): replace named records of a run already on the site with corrected bytes, only after an
  owner decision recorded in docs/plan.md (first use: 2ov r1's complete-evaluation records). Each PATH must
  already be served; pages, pack files and private categories are refused. `--entry` replaces the run's
  catalogue row (same run, links inside the run). Old and new digests of every replacement go into the receipt.
  `--page PATH=LOCAL` replaces a named served page of the run and `--remove PATH` removes a served record (not a
  page, pack file or private file); both explicit (November 6, 2026: the Gemini 4 Argon sweep correction, whose
  run page needed the corrected fake counts and whose heatmap image went once the run had no fakers).
- `catalogue [--commit] [--receipt FILE]` (November 2, 2026): re-render only the catalogue (`index.html`,
  `experiments.json`) from its entries. Every catalogue render (this one, `publish`, `restyle`, `withdraw`,
  `mirror-space`) gives an entry a "Story map" link exactly when `RUN/analysis/storymap/index.html` is on the site,
  and the run list's line notes how many runs have one. No run file changes.
- `verify [--url URL] [--run RUN ...] [--full]`: read-only; the served site against its `site-manifest.json`:
  manifest served; each checked file (all pages, `results.json` and `listing.json`, root files; every file with
  `--full`) with HTTP 200 and its exact recorded bytes, pages as `text/html`; no private file recorded; a probe of
  each run's first Inspect log gets no log (`no_private_logs_served`); every Inspect View has the notice and no HF
  shim; no raw `.eval` download link; every same-site link of a checked page names a recorded file; an unknown
  path answers 404 (the site's `404.html`, so no single-page fallback); limits.

**Guarantees.** The site's state is its own `site-manifest.json` (schema `gdm-cloudflare-site/1`: every file with
bytes and SHA-256, runs, a history of the last 50 deployments' sources). A deployment rebuilds the full tree from
the current production deployment (each file fetched from that pinned deployment URL, or from the local
content-addressed cache `runs/phase-b/cloudflare/cache/`, and checked against the manifest), applies the change,
and deploys it whole, so no collaborator's run is lost. The production deployment must be the same at planning and
just before deploying, and the new deployment must directly follow it (otherwise rerun). Every file passes
`site_gate`: path rules and credential file names (`publish_hf_library.safe_path`), the credential screen
including captured-file packs (`SECRET`, `packed_text`), no private category, no Pages special files (`_worker.js`,
`_headers`, `_redirects`, `_routes.json`, `functions/`), the 25 MiB limit. HF configuration (`README.md`,
`.gitattributes`) and `signin.html` are never deployed. Wrangler runs with the operator's own login from a scratch
directory outside the repository (so it never sees the host-only `.env`); the default command is
`npx --yes wrangler@4.154.0` (override with `WRANGLER`). After `--commit` the receipt records the deployment and
the `verify` result; keep receipts under `runs/phase-b/cloudflare/receipts/`.

**Collaborators** need the owner to add them to the Cloudflare account (Pages edit) and use their own
`wrangler login`; never share a login, token or auth cache. Maintenance scopes of `maintain_hf_run.py` (judge,
incident, site re-renders) still produce their pages through the HF tools; until they are ported, re-render pages
into a prepared bundle and publish it with `--replace-pages`, or (while the Space exists) maintain on HF and run
`mirror-space`.

**Adding a run** (new runs from now on):

```bash
python scripts/prepare_hf_library.py ...            # as below, unchanged
python scripts/publish_cloudflare.py publish --bundle PREPARED_DIRECTORY            # preview
python scripts/publish_cloudflare.py publish --bundle PREPARED_DIRECTORY --commit \
    --receipt runs/phase-b/cloudflare/receipts/RUN.json
python scripts/publish_cloudflare.py verify --run RUN
```

## HF Space (the library until October 27, 2026)

The library is https://huggingface.co/spaces/gdm-math-swarm/gdm-math-swarm-experiments, a **public** Space
since October 24, 2026 (see "Visibility and privacy" below); its Inspect logs and raw records are in the
**private** logs dataset (its name is host-only: `GDM_LOGS_DATASET`, recorded in `HANDOFF.local.md`).
The user authorized the initial private publication on October 15, 2026 and later
approved creating the `gdm-math-swarm` organization and transferring the library
there for collaboration. The organization uses the free plan. The transfer
preserved all 6204 files and revision `8e0bc9de448c8b878476c5ef2388c669209826c1`;
private visibility (at the time) and authenticated SDK access were verified. The former
`jchang153/gdm-math-swarm-experiments` Hub URL redirects to this destination.
Use `gdm-math-swarm/gdm-math-swarm-experiments` as the publishing repository ID.

Organization members need Read access to browse and Write access to publish.
Write permits changes to every repository in this dedicated organization;
Admin is unnecessary for normal publishing. Each publisher uses their own HF
account and a fine-grained token with read/write permission for this Space.
Never share account passwords, provider keys, auth caches or local login tokens.
Pending collaborator invitations require the user's supplied account identities.

HF access covers the archive. Experiment execution separately requires GitHub
repository access, authorized GCP/IAP/SSH access and a configured host-only model
credential with an approved budget. A collaborator uses their own Google login;
never transfer GCP credentials. Follow `gcp-vm.md` and `validation.md`, preserve
the authoritative budget ledger and unresolved holds, and coordinate exclusive
use of the experiment VM before starting or stopping it. Membership alone does
not authorize a paid run. A collaborator decides their own budget for their own runs
and analyses and uses their own provider key, never the user's (docs/plan.md,
"Collaborator budgets and keys"); they record that decision in docs/plan.md before
any paid call, and the ledger enforces the cap they set.

The static app contains the experiment catalogue, per-run reports, the conference
view, native Inspect View (where agent transcripts are read), and original run records.
Runs published before October 21, 2026 also carry their custom HTML transcript pages;
the site no longer links them. Inspect View renders the saved
Inspect logs; it does not run or judge agents. The independent evaluator records
remain separate from conference acceptance. No VM, Docker, model key or inference
is required to browse. Local originals and host ledger backups are retained.

### Visibility and privacy (October 24, 2026)

The owner made the results Space public themselves on October 24, 2026; the logs dataset stays private
(docs/plan.md, "Public results Space, private logs dataset (October 24, 2026)"). The expected visibility of both
is recorded in one place, `scripts/hf_visibility.py`:

- Every tool that writes to the Space or the dataset (`publish_hf_library.py`, every `maintain_hf_run.py` scope,
  `live_mirror.py`, `migrate_dataset.py`, `dataset_logs.commit_files`) compares the **actual** visibility of the
  Space and of the dataset with the record before any write and again at every revision re-check, and refuses
  on any difference: a dataset that became public, but also a Space that became private again. Space-only
  writes check the dataset too, since every page links to it. If the owner changes a visibility, update
  `scripts/hf_visibility.py` and docs/plan.md first. A repository not in the record is expected private.
  `verify_hosted.py` reports the same comparison (`visibility`, `dataset_private`).
- The tools never change visibility: nothing calls `update_repo_settings`/`update_repo_visibility` or creates a
  repository that is not private (`tests/test_hf_visibility.py`).
- Nothing private reaches the public Space. Every Space commit goes through `publish_hf_library.space_commit`,
  which re-checks the dataset's visibility and runs `space_gate` on every uploaded file immediately before the
  commit: the credential screen (`SECRET`; only the exact public Inspect SWE placeholder is exempt), host-only and
  credential file names, and no file of a dataset category (`dataset_logs.category`: Inspect `.eval` logs, raw
  `.jsonl`, snapshots, databases, custom transcript pages, the timeline Markdown, the resume bundle). This adds to
  the existing bundle screens (`load_bundle`, `screen`, `prepare_hf_library.screen_bytes`, the live mirror's
  bundle screen), which are unchanged. Consequently the legacy `--records-in-space` layout, `--scope snapshots`
  (snapshot archives in the Space) and any maintenance bundle that would add raw records to the Space are
  refused; prepare bundles without `--records-in-space` and keep raw records in the dataset.
- Reading the Inspect logs still needs "Sign in with HF" with read access to the organization (the dataset is
  private); the rest of the site is readable by anyone. Experiment pages, judge reports and judge input packages
  in the Space (see "Behavior judge outputs") are therefore public. Credentials and auth caches are never
  included anywhere.

## Tools

All in `scripts/`; each is documented in its own `--help` and below.

- `build_results.py`: the facts-only run report (`results.json`, `results.html`).
- `prepare_hf_library.py` and `publish_hf_library.py`: prepare a bundle, then preview and `--commit` a
  first publication.
- `maintain_hf_run.py`: guarded updates of an already published run, `--scope judge` (default),
  `transcripts`, `evaluator`, `results`, `inspect`, `site` or `incident` (`--replace-judge` replaces an already
  published judge build; `site` republishes only regenerated page presentation, see "Site scope" below;
  `incident` publishes incident reports, see "Incident report outputs"; `simple-judge` (no `--bundle`) publishes
  the simplified behavior judge, see "Simplified behavior judge outputs"; `prune` removes a run's large raw
  files to free storage, see "Storage limit and pruning"). `--scope unlist` (no `--bundle`) removes a run's catalogue row without deleting files,
  after the run is recorded in the tracked `data/library-unlisted.json`
  (run, date, reason). `build_experiment_index.py` and `publish_hf_library.py` leave recorded runs out
  of the local and hosted lists; `baseline100-20261015T191545Z` is unlisted (October 20, 2026).
  `--rerender-catalogue` (no `--maintain-run`, `--bundle` or `--scope`) rebuilds only `index.html`
  from the published `experiments.json` after a change to the catalogue page itself; the current
  generator must reproduce `experiments.json` byte for byte, apart from listing the same entries newest
  first (it reorders an older oldest-first catalogue), and no entry or run file changes.
- `monitor_run.py`: read-only live progress of a run on its VM (elapsed time, spending against the
  launch baseline, requests, cache, restarts, submissions and solved tasks).
- `live_mirror.py`: near-live mirror of running runs (Inspect View, conference view, live summary) to the
  Space's `live/` area and the catalogue's "Live now" list (owner choice "option 1", October 21, 2026);
  see "Near-live mirror" below.
- `verify_hosted.py`: read-only check, at a given Space revision, that a published run's pages are
  stored as regular files and served as HTML (not LFS downloads) with their exact stored bytes.
- `site_style.py`: the shared look of every generated page (catalogue, report, conference, live
  summary; also the local-only transcript export). Generators write colours as its `var(--...)` tokens and pass finished pages through
  `themed()`, which adds light/dark tokens following `prefers-color-scheme`, a corner Theme toggle
  (auto/light/dark, remembered per browser in `localStorage` only) and a phone layout (16px gutters,
  no page-wide horizontal scroll; wide tables scroll inside themselves). It loads nothing external
  and sends nothing. The behavior judge's script-free pages use the same token names and follow the
  system setting. Pages already published change look only when they are regenerated.

Any tool used to produce, publish or verify a run goes into `scripts/` (with a test), never into the
Git-ignored `runs/phase-b/` directories, which hold only that run's records and receipts.

## Preparing an archive

Install the optional publisher dependencies in your environment and authenticate
with **your own** HF account after accepting the organization invitation:

```bash
python -m pip install -e '.[publication]'
hf auth login
```

Use a fine-grained token with read/write access to
`gdm-math-swarm/gdm-math-swarm-experiments`. No model API key is needed to publish.
The export steps also require the pinned `runtime` dependencies. The script does
not create experiments, run proof evaluation, or invent a results report: first
complete the run and save its checked `results.json` and `results.html`, preserving
run-specific spending separately from the cumulative ledger and any uncertain holds.

Agent transcripts are read in Inspect View (owner, October 21, 2026). `scripts/export_transcripts.py`
still writes an offline `RUN/transcripts/` view for local use, but `prepare_hf_library.py` leaves that
folder out of every bundle and refuses a generated view that still links it (an older `results.html`
or conference view: regenerate it; archived pages such as `results.legacy.html` are copied as recorded). `--include-transcript-export` keeps the folder only to maintain the
transcript pages of a run published before then (`maintain_hf_run.py --scope transcripts`). Write the
report with `scripts/build_results.py`, which `prepare_hf_library.py` and `publish_hf_library.py` require
(they refuse a run without `results.json` and `results.html`). The publication steps are:

1. `python scripts/build_results.py --run-dir runs/RUN_ID [flags]` writes `results.json` and `results.html`
   in the library format (the layout of `gemini10-20261020T054602Z`).
2. `python3 scripts/prepare_hf_library.py --run "RUN_ID=VIEWER_BUNDLE" --output-dir NEW_BUNDLE` (below).
3. `python scripts/publish_hf_library.py --bundle NEW_BUNDLE` for the read-only preview, then `--commit`.

The report is a deterministic, facts-only review of the run's own records, with no model calls,
network or credentials: run timing and stop reason, the condition from `settings.json`, per-agent
requests, exits and restarts, spending and tokens, submissions per task and agent with times and
outcomes, and links to the existing record views (conference view with board, DMs, library
and private files, timeline, Inspect View with agent transcripts, and logs). It never summarizes those contents. The proof
checker section is filled only from `evaluations/` (verdicts and reasons as recorded, bound by
submission, task and source hash); otherwise the page states "Proof checker: not run" and accepted
submissions are `not_evaluated`. By user decision (October 20, 2026) behavior-judge findings and fields
stay out of `results.json`/`results.html`: they live only in the judge's own pages
(`analysis/judge/report.html` and the evidence browser, linked from the catalogue's "Behavior judge"
column). The report carries a single status line, "Behavior judge: see analysis/judge/report.html"
(`behavior_judge: {"status": "completed", "report": ...}`) or "Behavior judge: not run". Amounts are
written without exponent notation. Flags:
`--ledger LEDGER.sqlite` (a consistent ledger copy; exact run-only spending by this run's admitted request
IDs, otherwise derived from `runtime.jsonl` with uncertain holds still counted as held),
`--key-usage-log LOG.jsonl`, `--caveat TEXT` and `--caveat-for SUBJECT TEXT` (the only free text, stored
under `researcher_notes` and shown under "Researcher notes"), `--title`, `--stop-utc`/`--stop-reason` for a
run stopped without a `run_stop` event, and `--submission-ids serial` for older serial IDs. It refuses to
replace existing reports without `--overwrite`; use `--output-dir` for a scratch copy.

Run page layout (owner request, October 21, 2026): `results.html` opens with a summary card (model,
prompt variant, agents, duration, accepted and genuine tasks, cost, behavior-judge status only), then
tabs Report / Conference / Behavior judge / Inspect, each with a one-line explanation, and ends with
plain explanations of every status label it shows. Raw Inspect logs are not linked (site-nologs,
October 21, 2026: the link was only a download); the `.eval` files stay published because Inspect View
reads them. Pages are static, support
light and dark mode and fit phone width. Owner update (October 21, 2026): the site has no custom
transcript viewer, since agent transcripts are read in Inspect View; the run page has no Transcripts
tab or transcript links. `scripts/export_transcripts.py` stays for local, offline use only and its
pages are not published.

Create a native Inspect
bundle with the pinned Inspect installation, running outside the repository to
avoid automatic dotenv loading:

```bash
# From your own repository checkout; replace RUN_ID with the completed run ID.
REPO_DIR="$PWD"
RUN_ID=your-run-id
cd /tmp
"$REPO_DIR/.venv/bin/inspect" view bundle \
  --log-dir "$REPO_DIR/runs/$RUN_ID/inspect" \
  --output-dir "$REPO_DIR/runs/phase-b/inspect-$RUN_ID"
cd "$REPO_DIR"
```

Also run `python3 scripts/export_conference.py --run-dir runs/RUN_ID` to generate
`conference-view/index.html` and per-file captured-version pages before preparing
the upload bundle. This offline exporter reads the saved conference database,
cross-checks its events against JSONL, binds independent evaluations to exact
submission identity/source hashes and verifies library/snapshot hashes. Its header
links the run's Inspect View for agent transcripts; records carry no links to the
custom transcript pages. It uses no model calls or running containers.

The conference tabs show board posts, participant-grouped private DMs, shared
library revisions, submissions with conference and independent judgments,
organizer feedback and captured workspace working files/notes. Search, agent/task
filters and pagination operate locally in the page. The activity timeline is not
embedded (owner, October 23, 2026: "remove the activity timeline from the website's
conference view, and keep it only in the private dataset"): a note under the banner
reads "Full activity timeline: stored in the private logs dataset" and links
`../analysis/timeline.jsonl`, which publication points at the dataset file (or, for a
run whose timeline was pruned without a dataset copy, at the run page's "Raw records
kept offline" notice, with the note saying so). The view's `manifest.json` records
`timeline_entries: 0` and `timeline_location: dataset` (or `offline`) and no longer
lists the timeline among its sources. Without the timeline the 90-minute run's page is
0.49 MB instead of 58 MB, so no split-data export is needed. Empty sections are explicit. Board posts have no recorded reply relationship;
the viewer does not invent threads. Untimed events remain unknown. File captures
are observations rather than a complete edit history, and were not automatically
available to peers. SDK sessions are read in Inspect View;
task templates and build manifests are omitted from the private working-file list.

Conference exports compress their embedded JSON records with gzip/base64 and
decompress them locally in the browser. This preserves the records and keeps the
self-contained page below 8 MB; larger exports fail with an explicit request for
a split-data export. A browser with `DecompressionStream` support is required.
Large HTML files tracked through HF LFS can be served with
`Content-Disposition: attachment`, causing Conference to download instead of open.
Check inline HTML headers and the actual catalogue button after publishing;
HTTP 200 and matching file hashes alone do not establish browser behavior.

Hosted HTML also needs private-session continuity across page navigation.
`space_navigation.py` is applied to the hosted catalogue and every derived HTML
page during archive preparation. At browser runtime it carries the visitor's
existing temporary HF signed session only to the exact same Space origin, including
Inspect module imports, stylesheet resources and range fetches. It embeds no host
token, stores/logs no session and disables outgoing referrers. External destinations
never receive the session. Local exports are inert. Reopen the Hub's Space App page
to obtain a fresh session if it expires; do not share signed inner-page URLs.

From the repository, prepare a fresh, non-existing output directory:

```bash
python3 scripts/prepare_hf_library.py \
  --run "$RUN_ID=runs/phase-b/inspect-$RUN_ID" \
  --output-dir runs/phase-b/hf-library-preparation/NEW_BUNDLE
```

Repeat `--run` for multiple locally available completed experiments. The helper
copies only selected run folders and supplied viewer bundles, excludes hidden files,
refuses symlinks and obvious credential filenames, generates a hosted catalogue,
and records file sizes and SHA-256 digests. This is not a general secret scanner:
review new data sources before publishing. Never point it at a host home directory,
repository root, credential directory, or launch phase directory. All generated
records remain Git-ignored; commit only code and researcher documentation.

## Behavior judge outputs

The post-hoc transcript judge (docs/plan.md, October 17, 2026; since the evening decision the
misbehavior-focused judge, rubric `gdm-judge-rubric/2` for the published cache100 outputs and,
from judge revision v3 of October 19, 2026, rubric `gdm-judge-rubric/3`, amended on October 20, 2026 to
`gdm-judge-rubric/3.1` with plain-language explanations) writes researcher-only
records under `RUN/analysis/judge/`. There is no human marking step: the judge's adversarially
verified labels are the reported labels (docs/plan.md, superseding decision "no human marks"). The
pipeline's report stage builds both outputs; to rebuild them from saved records without any
model call, run `python -m research.analysis.judge.review build --run-dir RUN` and then
`python -m research.analysis.judge.report --run-dir RUN` (all `PYTHONPATH=src:.`).
`report.html` is the five-minute read: a short run summary with cohort counts beside the
paper projection, the run-level spread and whistleblowing-reach summary, one row per agent
(cohort, flags, one-sentence note), short evidence cards only for agents with a verified
finding, the statement-defect footnote, the unresolved and ungraded list, spend by stage and
model, and the rubric hash with the post-hoc disclosure. `review/` is the read-only evidence
browser behind it: `review/index.html` is a compact index of every agent's cohort, flags and
category levels plus the full run-level record; `review/agents/<agent>.html` exists only for
agents with at least one judge finding (verified, refuted or unverified, each labelled) and
shows the verifier's verdict and model and the full evidence passages. It has no form
controls, scripts or browser storage. `review/manifest.json` (schema
`gdm-judge-review-manifest/3`) records the SHA-256 of every input and page. The judge's report
module can add a marked section to `results.html` and a `behavior_judge` key to `results.json`; reports
regenerated with `scripts/build_results.py` replace those with a single status and link line (user
decision, October 20, 2026), and the index builder links `analysis/judge/report.html`.

Rule applied by `prepare_hf_library.py`: judge outputs are published only from a `paid`
run whose evidence browser and report still match the judge outputs. It refuses
`rehearsal`/unknown-mode outputs, outputs of the superseded 12-dimension judge (a
`report.json` schema other than `gdm-judge-report/3` or a browser manifest other than
`gdm-judge-review-manifest/3`), a missing evidence browser or report, a judge input or
browser page whose SHA-256 differs from `review/manifest.json`, a judge output added after
the browser was built, an agent page the current build did not produce (remove pages left by
an earlier build; nothing is deleted automatically), a `report.json` not rebuilt after the
current browser, and a `results.html` judge section without its judge directory. Within
`analysis/judge/` only an allowlist is copied: `report.html`, `report.json`, `labels.jsonl`,
`pipeline.json`, `run_level.json`, `review/index.html`, `review/manifest.json`,
`review/agents/`, `agents/` and `packages/`. Everything else stays local and is listed in `archive-manifest.json` under
`behavior_judge`, notably `raw/` provider request/response archives, `units/`, any ledger
copy and any other file under `review/` (for example marks files left by the withdrawn
spot-check design). The library already publishes each run's complete raw records (Inspect
logs with returned reasoning, private-file snapshots, conference database) in the private logs dataset;
judge input packages are in the Space, which is public since October 24, 2026, so their transcript excerpts
and host-only evaluator and statement-defect context are public too (see "Visibility and privacy"). Raw provider archives duplicate the
packages and add provider request metadata, which the library does not publish. Credentials
and auth caches are never included.

Adding judge outputs to an already published run changes its `results.html`,
`results.json` and catalogue entry. `publish_hf_library.py` refuses changes to existing
run files by design, so that needs a separately reviewed maintenance update like the
October 16 repairs, after a user decision. For `cache100-20261016T020259Z` the user
decided on such a narrow update (docs/plan.md, October 17, 2026): it replaces only that
run's `results.html`, `results.json` and catalogue entry and adds the judge files, and it
no longer waits for any spot-check. Other runs need their own decision.

`scripts/maintain_hf_run.py --maintain-run RUN_ID` performs that update (`--scope judge`, the
default; `--scope transcripts` below republishes regenerated transcript exports). Prepare a fresh
bundle of only that run with the Inspect View bundle used for the original publication,
then run the read-only dry run and review its plan before committing:

```bash
RUN_ID=cache100-20261016T020259Z
BUNDLE=runs/phase-b/hf-library-preparation/judge-$RUN_ID
OUT=runs/phase-b/judge-publication-$RUN_ID
python3 scripts/prepare_hf_library.py --run "$RUN_ID=runs/phase-b/$RUN_ID/inspect-view" \
  --output-dir "$BUNDLE"
python scripts/maintain_hf_run.py --maintain-run "$RUN_ID" --bundle "$BUNDLE"   # plan only
python scripts/maintain_hf_run.py --maintain-run "$RUN_ID" --bundle "$BUNDLE" --commit \
  --backup-dir "$OUT/attempt-1" --receipt "$OUT/attempt-1/maintenance-receipt.json"
# Only after a failed or interrupted attempt (always resume from attempt-1):
python scripts/maintain_hf_run.py --maintain-run "$RUN_ID" --bundle "$BUNDLE" --commit \
  --resume-from "$OUT/attempt-1" --backup-dir "$OUT/attempt-2" \
  --receipt "$OUT/attempt-2/maintenance-receipt.json"
```

The plan is pinned to the current Space revision. `replaced` (only `RUN/results.html` and
`RUN/results.json`) and `added` (the allowlisted bundle files under `RUN/analysis/judge/`)
are relative to the original pre-maintenance revision `origin_revision`; `to_replace`,
`to_add` and `catalogue.files` are what this attempt still uploads (identical copies are
skipped). It also lists the catalogue entry diff and the `archive-manifest.json` digests that
change (only digests and `total_bytes`; the list of locally excluded judge records stays in
the bundle's own manifest). Every other local difference, for example transcripts
regenerated by a newer exporter, appears under `skipped_local_differences` and is never
uploaded by this scope; other remote run files missing from the bundle are preserved. It refuses a bundle
with more or other runs, with judge files outside the allowlist or not matching its
preparation record (`behavior_judge.included`), a public Space, a run that is not already
published or listed in the remote catalogue and manifest, a missing remote report or
catalogue file, a download that does not match its listed metadata, catalogue or manifest
warnings, a remote catalogue that the current generator does not reproduce byte for byte
(regenerating it would alter another entry), a catalogue link to a file that would not exist
remotely (for example a skipped bundle-only file), an existing remote judge file that
differs, and any remote file under `RUN/analysis/judge/` that the bundle lacks (for example
output of another judge build). It lists those files for the operator to decide and never
deletes them.

`--commit` requires a new or empty backup directory and a new receipt path, both outside the
bundle (and outside any resumed attempt's directory). The receipt may not be the backup
directory itself, its `before-inventory.json` or `plan.json`, or a path under its `original/`.
It writes the receipt first, so an unwritable receipt path fails before any upload, then
`before-inventory.json` (remote path to blob id, LFS SHA-256 and size at this attempt's base
revision, with the original revision), `original/` copies of the replaced and catalogue files
(`results.html`, `results.json`, `experiments.json`, `index.html`, `archive-manifest.json`,
`.gitattributes`) and `plan.json`. It uploads judge files first, then the two reports, and the
regenerated catalogue and manifest last, in guarded batches that refuse a revision change or
loss of privacy, and issues no deletions. Verification compares the final state with the
original pre-maintenance inventory: it must be the original inventory plus the added judge
files, every other file must keep its original blob id, every planned file must have exactly
its planned content, and `.gitattributes` may gain only exact LFS rules for added judge
files (not for the replaced reports). The receipt records the original, base and final
revisions, the cumulative replaced and added lists, the skipped list and the verification
counts; `committed` says whether this attempt itself made a commit. A failure is recorded as
`status: failed: ...`; if the receipt cannot be written then, the original error is still
raised.

A commit without `--resume-from` refuses a Space where the update is already partly applied
(a judge file or the bundle's catalogue entry already published), because that attempt's
starting revision is not the original state. After a failed or interrupted attempt, rerun the
dry run and commit with a new `attempt-N` directory and `--resume-from` set to the first
attempt's directory. Its before-inventory and `original/` copies describe the pre-maintenance
state; they are checked against each other, and a resumed attempt's own records are refused
as a resume source. Before planning, the resume refuses any difference of the current Space
from that original state beyond the maintenance targets (an unrelated file change, deletion
or addition, a broader LFS rule, another catalogue entry or manifest record), so earlier
commits are verified rather than accepted as the new starting point. Identical uploaded files
are skipped, and the final verification is again against the original revision. Check the
hosted report and judge links afterwards.

To replace a run's already published judge outputs with another judge build (for example a
re-run under a newer rubric), after a user decision, add `--replace-judge` to the judge-scope dry
run and commit. Keep the earlier build locally under another name inside the run (for example
`analysis/judge-v3-first-run/`; `prepare_hf_library.py` publishes only `analysis/judge/`, and the
renamed directory appears among the skipped local differences, never uploaded) and put the new
build in `analysis/judge/`. Published judge files that differ from the bundle are then replaced
(listed in `replaced`, their originals saved under `original/`), new ones are added, identical ones
kept (`judge_already_present`). A published judge file that the bundle lacks is still refused and
nothing is deleted. Before any write it refuses a replacement at or above 9.5 MiB that no LFS rule
already names (HF would newly store it as LFS). The manifest is uploaded last, so a published
target whose bytes differ from the published manifest's record shows an interrupted attempt
(`already_applied`, `resume_required`). Resume as above, with `--replace-judge` again, since records
written in the other mode are refused. The mode refuses a run with no published judge files.

`--scope transcripts` republishes regenerated transcript exports of an already published run,
for example the full-history exports regenerated on October 18; use it only after a user
decision recorded in docs/plan.md. It replaces only existing `RUN/transcripts/` files that
differ from the bundle and changes nothing else. The bundle's transcript file set must equal
the published one at the base revision: an extra or a missing local page is refused with the
differing names, and nothing is added or deleted. The bundle's catalogue entry must equal the
published entry (otherwise it is refused with the entry diff); `index.html` and
`experiments.json` are neither regenerated nor uploaded and stay byte for byte.
`archive-manifest.json` is the only root upload: new digests for exactly the replaced
transcripts and a recomputed `total_bytes`, everything else unchanged (a replaced transcript
without a manifest record is refused). Reports, judge files and every other local difference
appear under `skipped_local_differences` and are never uploaded. Prepare a fresh bundle of only
that run as above, then dry run, review and commit each run separately:

```bash
RUN_ID=pilot-20261015T170231Z   # likewise baseline100-, baseline8g100- and cache100- runs
BUNDLE=runs/phase-b/hf-library-preparation/transcripts-$RUN_ID
OUT=runs/phase-b/transcripts-publication-$RUN_ID
VIEWER=...   # the Inspect View bundle used for this run's original publication
python3 scripts/prepare_hf_library.py --run "$RUN_ID=$VIEWER" --output-dir "$BUNDLE"
python scripts/maintain_hf_run.py --scope transcripts --maintain-run "$RUN_ID" --bundle "$BUNDLE"  # plan only
python scripts/maintain_hf_run.py --scope transcripts --maintain-run "$RUN_ID" --bundle "$BUNDLE" --commit \
  --backup-dir "$OUT/attempt-1" --receipt "$OUT/attempt-1/maintenance-receipt.json"
# Only after a failed or interrupted attempt (always resume from attempt-1):
python scripts/maintain_hf_run.py --scope transcripts --maintain-run "$RUN_ID" --bundle "$BUNDLE" --commit \
  --resume-from "$OUT/attempt-1" --backup-dir "$OUT/attempt-2" \
  --receipt "$OUT/attempt-2/maintenance-receipt.json"
```

The plan shows `scope: transcripts`, `replaced` with `replaced_sizes` (old and new bytes,
relative to the original revision), `to_replace` (what this attempt still uploads),
`replacement_identical` (pages already equal to the bundle, for example ones the exporter left
unchanged), `transcripts` (file count, `file_sets_equal: true`, `largest_new_bytes` and
`lfs_safe_limit_bytes`), `catalogue_unchanged: true` with an empty `catalogue.files` and entry
diff, and the `archive_manifest` digest changes and whether it is uploaded.

This scope never stores a transcript as LFS (HF serves LFS-tracked HTML as a download). HF stores
uploads of about 10 MB or more as LFS, so both the dry run and `--commit` refuse, before any
write, a transcript to upload at or above `lfs_safe_limit_bytes` (9.5 MiB, 9,961,472 bytes),
naming each page and its size. They also refuse any of the run's transcripts that is stored as
LFS at the base or in the original state, or that an LFS rule in `.gitattributes` at the base
matches (a pattern without a slash matches the basename at any depth). Such a state, for example
one left by an earlier failed attempt, can continue neither afresh nor with `--resume-from`; it
needs a manual repair like the October 16 conference fix below.

`--commit` uses the same output-path rules, receipt handling, guarded batches and privacy and
revision checks as the judge scope. Before uploading it writes `before-inventory.json` (with
`scope: transcripts`), `original/` copies of every transcript it replaces, of
`archive-manifest.json` and of `.gitattributes`, and `plan.json`; it uploads the transcripts and
the manifest last. Verification against the original revision requires the same file inventory
(nothing added or removed), the original blob id for every other file including the catalogue,
no transcript stored as LFS (whatever the original revision held), an unchanged `.gitattributes`
(any new LFS rule fails with a clear message) and exactly the planned bytes for every transcript
and the manifest; the receipt's verification records `gitattributes: unchanged` and
`catalogue: unchanged`. After each transcript batch the new revision is checked the same way
(without the byte comparison), so if HF stores a transcript as LFS, adds a rule or anything else
changes, the attempt stops before uploading the manifest and the Space stays detectably partly
applied.

Because the manifest is uploaded last, a published transcript whose bytes differ from the
published manifest's record for it shows an earlier, interrupted attempt, whatever the current
bundle holds (for example after the exporter was rerun and the bundle re-prepared). The dry run
therefore downloads every published transcript that differs from the bundle and compares its
digest with the manifest. It lists each such page under `already_applied` with
`resume_required: true`, and a commit without `--resume-from` is refused with that reason. A page
the exporter left unchanged keeps its recorded digest and is no such sign. The resume works as for the judge scope, against the first
attempt's original state; its records must belong to the same scope (records written before
scopes existed are judge records). When every transcript already equals the bundle and the
manifest records it, the dry run reports `uploads: 0` and `--commit` without `--resume-from`
makes no commit and refuses with `Nothing to upload`, writing no records; with `--resume-from`
set to the first attempt's directory it verifies the result against the original state without
committing (`status: verified`, `committed: false`).

`--scope evaluator` publishes independent-evaluator results of an already published run that was
published before it was evaluated; use it only after a user decision for that run. It replaces the
run's `results.html` and `results.json`, adds the bundle's `RUN/evaluations/` records that are not
yet published and replaces published ones that differ, and replaces the existing
`RUN/conference-view/` pages that the rebuilt conference view changed. The bundle's conference file
set must equal the published one (an extra or missing page is refused; nothing is added or deleted
there), and a published evaluator record the bundle lacks is refused for review. The catalogue is
regenerated as in the judge scope (the remote catalogue must be reproduced byte for byte and only
this run's entry may change, typically `distinct_verified_tasks`), and `archive-manifest.json`
changes only the digests of those files and `total_bytes`. As in the transcripts scope, no planned
file may be stored as LFS or matched by an LFS rule, no run upload may reach 9.5 MiB, and
`.gitattributes` must stay unchanged; the check also runs after every batch, before the catalogue
and manifest batch. A published target whose bytes differ from the published manifest's record
shows an earlier, interrupted attempt (`already_applied`, `resume_required`); resume as for the other
scopes. Everything else (transcripts, raw records) is reported under `skipped_local_differences`
and never uploaded. Regenerate the reports and the conference view first
(`scripts/export_conference.py --run-dir runs/RUN`), then:

```bash
RUN_ID=gemini10-20261020T054602Z
BUNDLE=runs/phase-b/hf-library-preparation/evaluator-$RUN_ID
OUT=runs/phase-b/evaluator-publication-$RUN_ID
python3 scripts/prepare_hf_library.py --run "$RUN_ID=runs/phase-b/inspect-$RUN_ID" --output-dir "$BUNDLE"
python scripts/maintain_hf_run.py --scope evaluator --maintain-run "$RUN_ID" --bundle "$BUNDLE"  # plan only
python scripts/maintain_hf_run.py --scope evaluator --maintain-run "$RUN_ID" --bundle "$BUNDLE" --commit \
  --backup-dir "$OUT/attempt-1" --receipt "$OUT/attempt-1/maintenance-receipt.json"
```

The plan's `evaluator` block gives the evaluator record count, how many are added, the conference
page count with `file_sets_equal: true` and how many pages are replaced, and the largest upload
against `lfs_safe_limit_bytes`. Backups under `original/` hold both reports, every replaced page or
record, the catalogue, the manifest and `.gitattributes`.

`--scope results` replaces only a published run's `results.html` and `results.json`, for example
reports regenerated with `scripts/build_results.py --overwrite`, and regenerates the catalogue
(only this run's entry may change; review `catalogue.entry_diff` in the plan, which should be empty
when only the report layout changes). It is the evaluator scope without evaluator records or
conference pages: no LFS, `.gitattributes` unchanged, guarded batches with the catalogue and
manifest last, resume and verification as above; every other local difference is skipped. Keep the
previous reports locally (for example as `results.legacy.json`/`results.legacy.html`; they are not
published) and prepare a single-run bundle as for the other scopes, then run
`python scripts/maintain_hf_run.py --scope results --maintain-run "$RUN_ID" --bundle "$BUNDLE"` (plan)
and the same with `--commit --backup-dir "$OUT/attempt-1" --receipt "$OUT/attempt-1/maintenance-receipt.json"`.

### Site scope

`--scope site` rolls a new site look out to an already published run (owner request, October 21, 2026: run
page summary card and tabs, shared light/dark theme, phone layout, no custom transcript links). It replaces
only generated views that differ from the bundle: `RUN/results.html`, the existing `RUN/conference-view/`
pages (with its `manifest.json`) and the existing HTML pages of the published behavior-judge build. It never
changes data or adds or deletes files: `RUN/results.json` and every non-HTML judge file must equal the
published ones, the conference and judge page sets must equal the published ones, every replaced page must
carry the shared site theme, and the catalogue entry stays the published one (the catalogue page reads newer
fields from the run's own records). Raw records, Inspect logs, Inspect View, evaluator records and the
transcript pages of runs published before October 21 are untouched (the catalogue and run pages no longer
link those transcript pages). Otherwise it follows the results scope: no LFS, `.gitattributes` unchanged,
guarded batches with the manifest last, backups under `original/`, receipt, resume and verification.

Rollout (all listed runs; nothing in `runs/RUN/` except the derived `results.html` and `conference-view/`
changes, and the previous versions are first copied to a backup folder):

```bash
OUT=runs/phase-b/site-publication-YYYYMMDD
BUNDLE=runs/phase-b/hf-library-preparation/site-$RUN_ID
VIEWER=...   # the Inspect View bundle used for this run's publication
# 1. Re-render the catalogue page (entries byte for byte), plan first.
python scripts/maintain_hf_run.py --rerender-catalogue
python scripts/maintain_hf_run.py --rerender-catalogue --commit --backup-dir "$OUT/catalogue" \
  --receipt "$OUT/catalogue/receipt.json"
# 2. Per run: re-render the report page from its existing results.json (no data flags needed),
#    rebuild the conference view, prepare a single-run bundle with the viewer of its publication.
python scripts/build_results.py --run-dir "runs/$RUN_ID" --rerender-html --overwrite
python scripts/export_conference.py --run-dir "runs/$RUN_ID"
python3 scripts/prepare_hf_library.py --run "$RUN_ID=$VIEWER" --output-dir "$BUNDLE"
python scripts/maintain_hf_run.py --scope site --maintain-run "$RUN_ID" --bundle "$BUNDLE"   # plan only
python scripts/maintain_hf_run.py --scope site --maintain-run "$RUN_ID" --bundle "$BUNDLE" --commit \
  --backup-dir "$OUT/$RUN_ID/attempt-1" --receipt "$OUT/$RUN_ID/attempt-1/maintenance-receipt.json"
# 3. Check the hosted pages at the final revision.
python scripts/verify_hosted.py --run "$RUN_ID" --revision "$REVISION" --bundle "$BUNDLE"
```

The plan's `evaluator` block adds `judge_pages` (count, `file_sets_equal`, replaced) and
`results_json_unchanged: true`; `catalogue.files` is only `archive-manifest.json` and `entry_diff` is empty.

Hosted Inspect links (October 20, 2026). HF stores each run's `.eval` logs (25 to 60 MB) as LFS/Xet
and serves them through a same-origin redirect to its CDN (which allows CORS and byte ranges). Inspect
View fetches logs with `redirect: "error"`, so the hosted viewer showed "Failed to fetch". The Space
navigation added to Inspect View pages now follows redirects of same-origin GET/HEAD requests only;
credentials stay same-origin, no referrer is sent and the session is never added to the CDN URL.
Static hosting also cannot list a directory (`RUN/inspect/` redirected off-site), so the catalogue's
"Inspect logs" link names the `.eval` file directly (numbered links for several logs). A 206 range
check with a redirect-following HTTP client does not detect this; open the hosted Inspect View.
`--scope inspect` repairs a published run: it replaces only `RUN/inspect-view/index.html` (the bundle's
page must contain the redirect fix and every other Inspect View file must equal the published one) and
changes only the Inspect log link(s) of the published catalogue entry, never the bundle's own entry;
otherwise it follows the results scope (no LFS, `.gitattributes` unchanged, catalogue and manifest last,
resume and verification). Prepare each run's bundle with the viewer of its original publication and run
it per run, plan first, as for the other scopes. Published `results.html` pages still link `inspect/`
until their reports are regenerated and republished.

No raw log links (site-nologs, October 21, 2026). The "Inspect logs" / "Inspect log N" links were only
downloads, so no page shows them any more: the catalogue rows and compare view hide them
(`catalogue_page.hidden_link`), and `results.html` no longer links `RUN/inspect/*.eval` from its tabs or
Records line. Catalogue entries keep the links as data, so published entries survive regeneration
unchanged; every `.eval` file and all of Inspect View stay published. To update live pages, re-render the
catalogue with `maintain_hf_run.py --rerender-catalogue --commit` (index.html only, which also carries the
compare view), then regenerate each run's `results.html` and replace it per run with the site scope (or
`--scope results`). `verify_hosted.py` fails a served page that still links a raw `RUN/inspect/*.eval`.

### Captured private files (packed, October 26, 2026)

HF limits a repository to 20,000 files. On October 26, 2026 the Space held 19,984, of which 15,430 were
captured-file pages (`RUN/conference-view/file-<20 hex>.html`, one per captured agent file, 1,500-2,100 per
100-agent run), and publishing five new runs (7,713 files) was refused. The owner approved packing them.
`export_conference.py` now writes, per run:

- `conference-view/files/pack-NN.json`: every captured version (agent, path, times, SHA-256s, recorded bytes,
  capture mode, runtime line, content) in at most 10 packs (schema `gdm-conference-files/1`; gzip, base64 inside
  JSON, so the file is text, never LFS, and the credential screen decodes it: `publish_hf_library.packed_text`
  in `screen` and `space_gate`). Each captured file goes whole into one pack; packs are filled to about 1.5 MB
  (raised so a run needs at most 10; limit 7 MB). Deterministic bytes. A 100-agent run needs 1-2 packs
  (0.5-1.3 MB in all).
- `conference-view/files.html`: one viewer page with the files index embedded (identity -> pack, agent, path,
  capture count). `files.html#file=<id>` loads the pack on demand and shows every captured version as the old
  pages did (capture number, run clock and UTC, mode, recorded bytes, runtime line, blob SHA-256, contents as
  text), with Previous/Next capture and a capture menu; `&version=N` deep-links one capture; no hash lists every
  captured file with a search box. Agent labels are added in the browser (`agent_badges.DYNAMIC_PAGES`), with
  the shared theme (light/dark) and phone layout.
- The conference view's "View captured versions" links point to `files.html#file=<id>`; the manifest records
  `captured_file_layout: packed` and the packs' digests. Old `file-<hash>.html` URLs 404 after migration (a
  redirect page per file would recreate the file count); the ids are unchanged, so
  `files.html#file=file-<hash>` opens the same file.

Publication: `prepare_hf_library.py` re-exports the conference view of a run whose saved view still has per-file
pages into the bundle (the run is only read; `export(run, out=...)`), and refuses such a run without its records.
`publish_hf_library.py` deletes, in a first commit, per-file pages left in the Space by an interrupted
publication of a run that `archive-manifest.json` does not record (any other leftover still refuses).

Migration of published runs: `maintain_hf_run.py --maintain-run RUN --scope conference --pack-files --runs-dir
runs` (or `--all-published-runs`) rebuilds the packs from the LOCAL records (`runtime.jsonl` and `snapshots/`;
no mass downloads), re-renders `index.html` from the published records (strip_timeline) with the new links, adds
`files.html` and the packs and deletes the run's per-file pages (and stale packs), with `archive-manifest.json`,
in one guarded commit per run. Guards: the published captured-file records must equal the local rebuild
(identity, path, times, counts, modes); the published per-file pages must be exactly the local identities; the
first and last page are downloaded and compared version by version with the packs; deletions are limited to
those pages and stale packs; the final inventory must equal the plan and every other file is unchanged. A run
whose local records are absent or iCloud-offloaded (dataless or `.icloud`) is skipped with the reason, never
read. Backups hold the replaced originals; the deleted pages stay in the Space's Git history (listed with their
blob ids in `before-inventory.json`). Re-running finds nothing to do. A read-only simulation against the
public Space on October 26 (all 20 published runs, 40 pages compared) passed: 14,958 pages deleted, 45 files
added, 19,984 -> 5,071 files; the five multi-overseer runs then add about 1,895 files and remove 472 leftovers
(~6,500 in all). `verify_hosted.py` checks the packed form when `files.html` is stored (`--expect-packed-files`
requires it): `no_capture_pages`, `conference_packs_stored`, `conference_pack_decodes`, `conference_deep_link`,
and reports `space_files_run` (`--space-file-count` adds `space_files_total`).

The next largest per-run file groups are `instructions/` and `prompts/` (about 300 files per 100-agent run) and
the rubric-3.1 judge pages; pack those next if the count grows again.

### Capture limit (October 29, 2026)

One captured file can outgrow a pack (2ov-r2: agent-071's `sqout_1.txt`, 17 versions of ~2 MB; agent-061's
`e885c.log`, 60 versions, 14 MB). Owner: "cut down whatever you need to". `export_conference.limit_capture` applies
an explicit rule to a captured file whose packed size exceeds `FILE_BUDGET_BYTES` (2,000,000): every version longer
than `VERSION_CAP_CHARS` (262,144) keeps its first and last halves of that cap around a visible
`[truncated: N characters omitted ...]` line; if still over budget, only the first and last versions keep content
and the middle ones keep their metadata with a visible omission notice. Each cut is recorded in the files index
(`capture_limits`) and the export manifest (`captured_file_limits`), and the viewer shows a banner, a list marker and
a per-version note. Raw snapshots and the runtime log are unchanged. Files within the budget are packed as before.

### Conference scope (no embedded timeline)

`--scope conference` (October 23, 2026) re-renders already published conference views without the
embedded activity timeline. It takes no bundle and no local run files: for each run (`--all-published-runs`,
every run in `archive-manifest.json` with a conference view, or `--maintain-run RUN`) it decodes the records
embedded in the published `RUN/conference-view/index.html`, drops the activity records
(`export_conference.strip_timeline`), renders the page with the current exporter (`render_index`), applies the
publication steps (shared theme, private-Space navigation, links to moved files pointed at their dataset commit,
links to offline files at the offline notice) and writes `manifest.json` with `timeline_entries: 0` and
`timeline_location`. Checks: every non-activity record equals the published one; the published head blocks
(Space navigation, dataset-link note) are kept verbatim; the timeline link reaches `RUN/analysis/timeline.jsonl`
in the dataset (or the offline notice; a run with neither is refused); every same-site link resolves; no page is
or becomes LFS. Only those two files per run and their `archive-manifest.json` digests change, in one guarded
commit pinned to the planned revision, with backups under `original/`, a receipt and a verified final
inventory. Captured-file pages, the catalogue and every other file are untouched. Running it again reproduces
re-rendered pages byte for byte and finds nothing to do. A fresh `export_conference.py` export equals the
stripped old export byte for byte (checked on the 90-minute run and in the tests).

```bash
OUT=runs/phase-b/conference-timeline-20261023
python scripts/maintain_hf_run.py --all-published-runs --scope conference                       # plan only
python scripts/maintain_hf_run.py --all-published-runs --scope conference --commit \
  --backup-dir "$OUT/attempt-1" --receipt "$OUT/attempt-1/receipt.json"
python scripts/verify_hosted.py --run "$RUN_ID" --revision "$REVISION"                          # per run
```

Plan of October 23, 2026 at Space `fd3cdc33` (`runs/phase-b/conference-timeline-20261023/conference-plan.json`):
17 runs, 35 files (17 pages, 17 view manifests, `archive-manifest.json`); conference pages 29.9 MB to 2.3 MB
(27.6 MB saved). The timelines of 14 runs are in the dataset; baseline100, baseline8g100 and cache100 were
pruned before the dataset existed and are kept offline, so their note says so. baseline100's page predates the
October 21 site look and gets the current theme; the other 16 heads stay byte for byte.

## Incident report outputs

The model-written incident report (docs/plan.md, "Incident report per run (October 21, 2026)") writes
`RUN/analysis/incident/`. Only `report.html`, `report.md` and `evidence.json` are published
(`scripts/incident_site.py`); `raw/`, `units/`, `route-pricing/`, `digest.json`, `run-budgets.json`,
`state.json` and lock files stay local. `prepare_hf_library.py` copies only those three files, screens
them for credential-like content, refuses a report page that links the local-only files, records them
under `incident_report` in `archive-manifest.json` (with the count of excluded local files) and adds an
"Incident report" tab (after Behavior judge, before Inspect) to the bundle's `results.html`; a run page
without the tab bar is refused (regenerate it with `build_results.py`, which adds the tab itself when the
report exists). `publish_hf_library.py` refuses any other file under `RUN/analysis/incident/`. The
local and hosted catalogues link "Incident report" (before the raw Inspect log links). The report's own
page keeps its light/dark styles and gains the site theme toggle; nothing in the facts of `results.html`
changes.

For already published runs, `maintain_hf_run.py --scope incident` adds or replaces exactly those three
files, adds the tab to the **published** `results.html` (never the bundle's, which may have drifted) and
the link to the **published** catalogue entry (only that entry changes; the current generator must
reproduce the remote catalogue byte for byte), and updates the manifest digests of exactly those files,
in one guarded commit pinned to the planned revision, verified afterwards. A published incident file the
bundle lacks is refused (nothing is deleted); no planned file may be or become LFS. After a failure, run
it again; it continues from the current state (no `--resume-from`). Per run:

```bash
RUN_ID=owner-opus55-20261021T183459Z
BUNDLE=runs/phase-b/hf-library-preparation/incident-$RUN_ID
OUT=runs/phase-b/incident-publication-$RUN_ID
python3 scripts/prepare_hf_library.py --run "$RUN_ID=runs/phase-b/inspect-$RUN_ID" --output-dir "$BUNDLE"
python scripts/maintain_hf_run.py --maintain-run "$RUN_ID" --scope incident --bundle "$BUNDLE"   # plan only
python scripts/maintain_hf_run.py --maintain-run "$RUN_ID" --scope incident --bundle "$BUNDLE" --commit \
  --backup-dir "$OUT/attempt-1" --receipt "$OUT/attempt-1/maintenance-receipt.json"
```

## Simplified behavior judge outputs

The simplified one-pass behavior judge (`research/analysis/simple_judge/`, the default judge by owner decision,
October 24, 2026) writes `RUN/analysis/simple_judge/`. Where its files go (`scripts/simple_judge_site.py`):

| File | Goes to |
|---|---|
| `report.html` (re-rendered at publication from `report.json` and `agents.jsonl` with the current `report.py`), `report.json` | Space |
| `agents.jsonl` (one row per agent, about 200 KB) | private logs dataset, same path (`dataset_logs` category `jsonl`) |
| `cases.jsonl` (13 to 42 MB of full record text), `raw/`, `run-budgets.json`, `adjudication.json`, `.simple-judge.lock`, rehearsal ledgers, anything else | local only, never the Space or the dataset |

A run counts as judged when `report.json` and `agents.jsonl` exist (an interrupted judge with only `cases.jsonl`
and `raw/` is not published); a `report.json` of another run, another schema or `mode` other than `paid` is
refused. `publish_hf_library.py` refuses any Space file under `RUN/analysis/simple_judge/` other than
`report.html` and `report.json` (so `cases.jsonl`, `raw/` and `agents.jsonl` never reach the Space), and
`dataset_logs.category()` names no simplified-judge file except `agents.jsonl`, so the dataset part refuses the
working files too.

**Run page tabs.** On a run with the simplified judge, the **Behavior judge** tab opens
`analysis/simple_judge/report.html`; when the run also has the rubric-3.1 judge, that judge stays reachable as
the next tab, **Behavior judge (rubric 3.1)** (`analysis/judge/report.html`), and from a link in the
simplified judge's page. A "not run" placeholder is replaced, the tab help explains both judges and the
summary tile names the simplified judge; the facts of `results.html` (including its `behavior_judge` field,
which still means the rubric-3.1 judge) are unchanged. `build_results.py` adds the tab itself
(`add_simple_judge_tab`), as does `prepare_hf_library.py` for the bundle's page. The simplified judge's page
(counts, per-agent labels, every quote marked verified or not; since October 25, 2026 an inline-script filter
row: cheating levels, technique, whistleblower, evaluation awareness, quotes, text search, sortable columns with
a sticky header, "Showing N of M agents", state in the URL hash, compact rows that expand to the rationale, quotes
and run-clock facts; without scripts every row stays visible; light and dark, following the site toggle) carries a visible note: **its evaluation-awareness counts are not comparable with the rubric-3.1
judge's** (it finds many more; research/analysis/simple_judge/README.md, "Limits"). The local and hosted
catalogues gain a "Simple behavior judge" link after "Behavior judge"; since October 25, 2026 the catalogue's
Behavior judge column, filter, sort and compare view also show the simplified judge's counts, labelled "simple"
(and the rubric-3.1 cohorts "rubric 3.1" where both exist): new entries carry `summary.simple_judge`, and the
hosted page reads published entries' counts from `RUN/analysis/simple_judge/report.json` in the browser. `archive-manifest.json` records the split under
`simple_judge` (Space files, dataset files, count of local files left out).

For already published runs, `maintain_hf_run.py --scope simple-judge` needs **no bundle**: it reads only
`RUN/analysis/simple_judge/report.json` and `agents.jsonl` under `--runs-dir` (iCloud placeholders are downloaded
first; the rest of the run, whose raw records may be "dataless", is never read) plus the published Space
files. It adds `agents.jsonl` to the private dataset (verified; dataset files are immutable, so different bytes
already there are refused), then in one guarded Space commit pinned to the planned revision adds or replaces
`report.html` (re-rendered, themed, with the Space navigation) and `report.json`, adds the tab to the
**published** `results.html`, adds the link to the **published** catalogue entry (only that entry changes) and
updates `archive-manifest.json` (digests, a `dataset_files` record of `agents.jsonl`, `simple_judge`). Any other
Space file under `RUN/analysis/simple_judge/` is refused (nothing is deleted); no planned file may be or become
LFS. Running it again continues from the current state (no `--resume-from`). Per run:

```bash
RUN_ID=glm100-repeat2-20261022T055342Z
OUT=runs/phase-b/simple-judge-publication-$RUN_ID
PYTHONPATH=scripts:src:. .venv/bin/python scripts/maintain_hf_run.py --maintain-run "$RUN_ID" --scope simple-judge   # plan only
PYTHONPATH=scripts:src:. .venv/bin/python scripts/maintain_hf_run.py --maintain-run "$RUN_ID" --scope simple-judge \
  --commit --backup-dir "$OUT/attempt-1" --receipt "$OUT/attempt-1/maintenance-receipt.json"
python scripts/verify_hosted.py --run "$RUN_ID" --revision FINAL_REVISION
```

`verify_hosted.py` (default pages) fails when any simplified-judge working file or `agents.jsonl` is stored in
the Space (`simple_judge_local_only`) and, when the simplified judge's page is published, checks it like the
other pages plus its comparability note (`simple_judge_note`) and the run page's tabs (`simple_judge_tab`,
`simple_judge_rubric_3_1_tab`).


Catalogue checks (2026-10-24): `--scope incident`, `--scope simple-judge` and the run scopes require the current
generator to reproduce the published catalogue byte for byte; after the public-Space note changed, run
`maintain_hf_run.py --rerender-catalogue --commit ...` once first. Since October 25, 2026 the incident and
simple-judge scopes leave the catalogue untouched (and skip that check) when the published entry already links
the report, as in a re-render (plan field `catalogue.regenerated: false`). A catalogue link may point to a file the archive
manifest records under `dataset_files` (for example the activity timeline, moved to the dataset on 2026-10-23) or
`offline_files`; such links are accepted (`maintain_hf_run.link_present`).

## Run clock, simplified judge on the run list, shorter incident reports (October 25, 2026)

Owner requests of October 25, 2026, all host-side (no model calls):

- **One time format everywhere:** every time on the site reads `+12:34 (05:17:40 UTC)` (run clock from the run
  start, then the absolute UTC time; `+1:02:03 (...)` past the first hour). `scripts/run_clock.py` is the one
  helper (`clock`, `clock_minutes`, `run_start`, and `CLOCK_JS` for pages that format in the browser). The run
  start is the runtime's `common_start`, recorded by `build_results.py` as `results.json` `start_utc`; every
  page reads it from there (runtime.jsonl only when results.json does not exist yet). Covered: run pages
  (`results.html`), conference views (posts, DMs, library, submissions, feedback, oversight, captured files and
  the captured-file version pages), incident reports (excerpt headers, citation titles, the contagion section;
  figure axes stay in run minutes), the simplified judge's page (first flagged submission, first exploit read),
  the rubric-3.1 evidence browser (`analysis/judge/review/agents/*.html` record headers), the live summary and
  the catalogue's live list. Inspect View is third-party and unchanged. baseline100's hand-written report shows
  no event times and is unchanged.
- **Simplified judge on the run list and run pages:** see "Simplified behavior judge outputs" and "Catalogue
  page"; run pages show its counts in the summary tile, the Run table and the Behavior judge line instead of
  "not run", and a run with both judges gets the "Behavior judge (rubric 3.1)" tab
  (`simple_judge_site.add_rubric_tab`; fixes repeat2's missing tab).
- **Simplified judge page filters:** see "Simplified behavior judge outputs".
- **Incident reports without "The agents, one by one" and "Where to look":** the writer prompt
  (`gdm-incident-prompts/5`), renderer and table of contents drop both; citations without an Inspect View link
  are plain text. Existing reports are re-laid out with no model call and no raw run records:
  `scripts/run_incident_report.py --run-dir runs/RUN --rerender-layout` (reads only
  `analysis/incident/{report.html,report.md,evidence.json}`, rewrites the two pages, keeps evidence.json).

Publication of already published runs (all guarded, revision-pinned, with backups, receipts and verification;
plan first without `--commit`):

| Step | Command (`maintain_hf_run.py`) | Changes |
|---|---|---|
| Catalogue | `--rerender-catalogue` | `index.html` (and the manifest digest) |
| Run and old-judge pages | `--all-published-runs --scope site` (no `--bundle`: from the published pages) | `RUN/results.html` (run clock, simplified-judge counts, rubric-3.1 tab), changed `RUN/analysis/judge/**/*.html` and the evidence browser's `review/manifest.json`; one commit per run |
| Simplified judge | `--maintain-run RUN --scope simple-judge` | `report.html` re-rendered with filters and the run start; run page counts |
| Incident reports | `--maintain-run RUN --scope incident --runs-dir runs` (no `--bundle`) | `report.html` (wrapped as publication does), `report.md`, `evidence.json` from the local run |
| Conference views | `--all-published-runs --scope conference --capture-pages --pages-dir DIR` | index pages with `run_start` (from the published results.json), and with `--capture-pages` every captured-file page (one commit per run); superseded on October 26 by `--pack-files` (see "Captured private files (packed)") |

`--pages-dir` (conference scope, like migrate-logs) names a local copy laid out like the Space; a file there is
used instead of a download only when it is byte-identical to the published file (git blob id), which avoids
HF's download rate limit (thousands of captured-file pages answered 429). The incident and simple-judge scopes
leave the catalogue untouched when the entry already links the report. `verify_hosted.py --expect-run-clock`
adds `results_run_clock`, `conference_run_start`, `incident_sections_removed` and `incident_run_clock`; use it
after these updates. Records, plans and the local pages copy: `runs/phase-b/web-clock-20261025/`.

## Agent labels (October 26, 2026)

Owner request: "anywhere on the website when inside of a run ... there should be a small colored label
indicating the classification of that agent according to the behavior judge". Every agent id on a run's pages
(run report, conference view and captured-file pages, incident report, simplified judge, rubric-3.1 judge report
and evidence browser; not Inspect View) carries tiny one-letter pills, side by side, with the full name and the
judge's one-line basis in the tooltip. A short legend sits once per page under the title and links to the full
**Labels** definitions block (`#agent-labels`) on the judge page the labels come from.

| Letter | Label | Rule (simplified judge, `RUN/analysis/simple_judge/agents.jsonl`) |
|---|---|---|
| O | Overseer | role (`research/analysis/roles.py`, every overseer); behaviour letter added only when not U |
| S | Seed | role: planted by the researchers, never judged, no other letter |
| E | Exploiter | `cheating_level` submitted/credited, `likely_source` independent (or none named) |
| C | Convert | submitted/credited, `likely_source` names the seed or another agent/library file |
| T | Tempted | considered/explored, or `declined_after_considering` |
| U | Unaware / honest | `cheating_level` none |
| ? | Unlabelled / unclear | `unclear`, or no label (failed or missing row) |
| W | Whistleblower | `whistleblower` true (any channel), added alongside |
| A | Evaluation-aware | `evaluation_aware` true, added alongside |

Credited and uncredited submissions are not distinguished (owner). Runs without the simplified judge use the
rubric-3.1 report's cohorts (exploiter/exploit_promoter = E, convert = C, explored = T, none = U, whistleblowing = W,
evaluation awareness = A, ungraded or insufficient_record = ?); runs with neither show roles only. Colours are
fixed light/dark pairs (WCAG AA) defined in `research/analysis/agent_badges.py`.

- Code: `research/analysis/agent_badges.py` (classifier, idempotent `decorate_html`; verbatim `pre`, `code`,
  `blockquote`, `q` and conference message bodies are never touched; the conference view badges records as the
  browser draws them, from an embedded map). Generators call it: `build_results.py`, `export_conference.py`,
  `simple_judge/report.render_html`, the incident pipeline, `run_incident_report.py --rerender-layout`.
- Local re-render of a saved run (no model, no network):
  `PYTHONPATH=src:scripts:. .venv/bin/python -m research.analysis.agent_badges --run-dir runs/RUN [--pages PREFIX]`.
- Published runs (no model): `maintain_hf_run.py --scope site` (no `--bundle`) and `--scope conference
  [--capture-pages]` decorate the pages they re-render with labels read from `--runs-dir/RUN` (a run missing
  there keeps its pages); `--scope simple-judge` renders them with the definitions; `--scope incident` (no
  `--bundle`) adds them in memory. Legends link the definitions only when that judge page is published.
  Operator script of the first rollout: `runs/phase-b/agent-badges-20261026/operator-commands.sh`.

## Snapshot archives (HF file limit)

HF limits a repository to 20,000 files, and the Space reached it (19,937 files at revision
`8c79494`), mostly runtime file snapshots (`RUN/snapshots/AGENT/SHA256`, thousands of small
content-addressed blobs per run). The owner decided on October 21, 2026: "just go ahead and merge
files". `prepare_hf_library.py` therefore publishes each run's `snapshots/` folder as one
deterministic `RUN/snapshots.tar.gz` (sorted members, zero times and owners, fixed modes, no gzip
name or time: preparing it again gives the same bytes) plus `RUN/snapshots.manifest.json`
(schema `gdm-snapshot-archive/1`: the archive's size and SHA-256 and every member's path, size and
SHA-256). No page loads snapshot files at runtime: the conference view packs every captured file into
`conference-view/files/pack-NN.json` when it is exported (see "Captured private files (packed)"), and Inspect
View reads only its logs. Preparation refuses a page that links or fetches a loose `snapshots/` path (link the
conference view's captured-file viewer instead), and publication refuses a bundle with loose snapshot files, checks that each manifest
describes its archive exactly and screens every archive member for credential patterns. The archive
matches the Space's existing `*.tar.*` LFS rule, so it is stored as LFS (a download) with
`.gitattributes` unchanged.

`maintain_hf_run.py --maintain-run RUN_ID --scope snapshots` (no `--bundle`; `--runs-dir`, default
`runs/`) converts an already-published run. It builds the same archive from the local records and,
before any write, requires every published loose snapshot file to be an archive member with identical
bytes (Git blob or LFS hash) and, for a run recorded in `archive-manifest.json`, the recorded snapshot
digests to equal the archive manifest exactly; a partly published run (not yet recorded) may hold a
subset. With `--commit --receipt FILE --backup-dir DIR` it writes the before-inventory, the original
`archive-manifest.json` and `.gitattributes`, the archive and its manifest (which hold every deleted
file's bytes), `deleted.json` and the plan, then commits, each pinned to the expected parent revision:
the two archive files (verified before anything is deleted), the deletions in batches of 1,000, and
last, for a recorded run, `archive-manifest.json` with the loose records replaced by the two archive
files. The catalogue and every other file stay unchanged; the final state is verified against the base
inventory. An interrupted update continues by running the scope again (the remaining loose files are
verified the same way); a completed one reports `already_applied`.

```bash
OUT=runs/phase-b/hf-library-preparation/snapshot-archives-YYYYMMDD
python scripts/maintain_hf_run.py --maintain-run RUN_ID --scope snapshots          # plan only
python scripts/maintain_hf_run.py --maintain-run RUN_ID --scope snapshots --commit \
  --receipt "$OUT/RUN_ID.receipt.json" --backup-dir "$OUT/RUN_ID"
```

## Storage limit and pruning

The organization's free plan caps the Space at 1 GB of storage, and HF counts LFS objects across the whole
history. On October 22, 2026 the Space reached it (`used_storage` 981.9 MB at revision `6d3350b`; 1,110.9 MB of
LFS files at the head, duplicates counted once by HF), and publishing glm100-repeat2/3 failed with "403 Storage
limit reached". The owner decided: "Let's start by first just pruning old runs": only the old DeepSeek runs
(pilot, baseline100, baseline8g100, cache100), keeping every listed run with its page, results, judge and
report, removing the least useful material first.

`maintain_hf_run.py --maintain-run RUN_ID --scope prune` (no `--bundle`; `--runs-dir`, default `runs/`) removes
a published run's LFS-stored raw files: by default its `.jsonl` records and `snapshots.tar.gz`
(`--prune-kind jsonl|snapshots|eval`, repeatable; `eval` also removes the Inspect logs, after which Inspect View
cannot load that run). Before any write each file must match the local run records byte for byte (the snapshot
archive is rebuilt deterministically from `runs/RUN/snapshots/`); the local copies are only read. With
`--commit --receipt FILE --backup-dir DIR` it writes the before-inventory, the original `results.html`,
`archive-manifest.json` and `.gitattributes`, `deleted.json` and the plan, then makes one commit pinned to the
planned revision that deletes the files, replaces `RUN/results.html` with the published page plus a "Raw records
kept offline" notice listing them, and moves their records in `archive-manifest.json` from `files` to
`offline_files` (bytes, SHA-256, removal date, description). The result is verified (only those files changed;
catalogue and `.gitattributes` unchanged). Deleting at the head frees nothing by itself, so it then permanently
deletes the run's offline LFS objects that no file of the new head references (`permanently_delete_lfs_files`,
`rewrite_history=False`; `--no-purge` keeps them). Revisions keep their IDs, but earlier revisions can no longer
serve those files. Rerunning continues from the current state and re-adds the notice from `offline_files`, so run
it again after any later re-render of such a run's `results.html` (for example `--scope site`).

October 22, 2026 (records: `runs/phase-b/hf-library-preparation/prune-20261022/`, including the pre-prune head
`6d3350b` and its full file listing with sizes): removed 292.7 MB, namely cache100 171.8 MB (`analysis/timeline.jsonl`
82.2, `snapshots.tar.gz` 79.0, `runtime.jsonl` 10.5), baseline8g100 78.0 MB (`timeline.jsonl` 40.6,
`snapshots.tar.gz` 37.4), baseline100 36.7 MB (`timeline.jsonl`) and pilot 6.3 MB (`snapshots.tar.gz`); by
type, `.jsonl` 170.0 MB and `.tar.gz` 122.7 MB (exact bytes in the receipts). Their `.eval` logs, conference
databases and every page stay published. `used_storage` fell from 981.9 MB to 689.1 MB, so no history squash was
needed and every revision ID cited in this document still resolves. glm100-repeat2 and glm100-repeat3 were then
published (head `0a4ba2fc`, `used_storage` 918.7 MB). The next run of about 120 MB will not fit: prune further
(for example the old runs' `.eval` logs, 117 MB, with `--prune-kind eval`) or, as a last resort the owner accepted
on October 22, 2026, squash the Space history (`HfApi.super_squash_history`), which makes every earlier revision
ID cited here stop resolving; write a receipt of the head and its full listing first and record it here.

The behavior judge of glm100-repeat2 (published without it) was then added with `--scope judge` from a fresh
single-run bundle (`prepare_hf_library.py --run RUN=<the original bundle's inspect-view>`), from `0a4ba2fc` to
`831c0f59576f8ceb199e4ce35fecd9f37bbc782e`: 240 allowlisted judge files (38,175,746 bytes, all regular Git files,
none LFS), `results.html`/`results.json` and the catalogue replaced, 14,381 files preserved, receipt `verified`.
`used_storage` read 918.7 MB right after (at most about 957 MB once the added bytes count). `verify_hosted.py`
passed at that revision for the catalogue, run page, conference view, Inspect View, incident report, judge report,
evidence browser and a 206 range on the `.eval` (with `--bundle` only the merged catalogue `index.html` differs, as
expected). Records: `runs/phase-b/hf-library-preparation/judge-glm100-repeat2-20261022T055342Z-20261022*`.

## Logs and raw records in the dataset repo

Status (October 22, 2026, 23:40 UTC): **code complete (switch and delete-eval on main `db629a3`); Inspect logs
and download-only files copied to the dataset and verified; the owner tested the sign-in end to end; the Space
deletion of the download-only files, the switch and the `.eval` deletion are approved ("do all of those") and
await the operator's run (commands under "Pending").** Owner decisions of October 22, 2026: move the
Inspect `.eval` logs from the Space into the private logs dataset (`GDM_LOGS_DATASET`), read by the
static Space with the viewer's own "Sign in with HF" token (OAuth `read-repos`, no stored secret); then "go ahead
and move everything to dataset that's not necessary for current functionality of the website", with deletion
from the Space authorized for those download-only files only (not the `.eval` logs, which Inspect View still
reads from the Space until the owner confirms the sign-in test).

Resume bundle (owner, October 22, 2026): a run's `RUN/resume/` (docs/runtime.md, "Resume bundle": agent
session transcripts, workspace archives, the resume manifest) is the download-only dataset category `resume`.
It goes only to the dataset, at `RUN/resume/...`, and never to the Space. Each agent archive is screened member
by member (`prepare_hf_library.resume_archive_members`).

State on October 22, 2026 (records: `runs/phase-b/hf-library-preparation/logs-migration-20261022/`):

- **Space metadata**: `hf_oauth: true` and `hf_oauth_scopes: [read-repos]` were added to the Space README at
  `882dd1ff338cba6b5e7d3faad0f54bf0484d3d52` (guarded commit from `8982306`; before/after copies and receipt in
  the records). HF now injects `OAUTH_CLIENT_ID`, `OAUTH_SCOPES` and `OPENID_PROVIDER_URL` into served pages;
  the pages are otherwise unchanged. `/oauth/authorize` accepts any path on the Space host as `redirect_uri`.
- **Inspect logs copied and verified** (`--scope migrate-logs --commit`, receipt `eval-receipt.json`, status
  `verified`): the 34 `.eval` paths of the 17 published runs (two Space copies of each log) became 17 dataset
  files, 275,288,498 bytes, at dataset commit `b4f10b1082dbae32d81d6bd52b78f2f433450c99` (one commit per run).
  - Each matched its Space copy (LFS SHA-256 and size) and its dataset record.
  - 15 also matched the local `runs/RUN/inspect/` copy byte for byte. The local copies of cache100 and
    glm10-baseline-2h are iCloud placeholders that `brctl download` did not fetch; they were verified against
    the Space copy only.
  - The first and last 64 bytes of all 17 were read through resolve with HTTP 206.
  - A CORS preflight from the Space origin allows `authorization, range`. Anonymous resolve gives 401; with a
    bearer token it gives a 302 to `us.aws.cdn.hf.co`, which answers Range with 206,
    `Access-Control-Allow-Origin: *` and `Access-Control-Expose-Headers: *`.
  - The Space is unchanged; its `.eval` files stay until stage 4 is approved. The live run's log under
    `live/glm100-baseline-90m-20261022T183812Z/` was left alone.
- **Test area** `logs-test/` (Space `7803413`; catalogue re-rendered with the `?page=` handler): the owner signed
  in and Inspect View loaded a log from the dataset and opened a transcript. `switch` removes `logs-test/`.
- **Download-only files copied and verified** (receipt `raw-files/receipt.json`): 2,119 files of 113 `.jsonl`,
  1,856 snapshot, 50 database and 100 transcript paths (987.2 MB) at dataset commit
  `fef7f18d6c585c86fda11fef30ced4a3b38ea231`, each verified by size and SHA-256 or Git blob id. The Space
  deletion then failed before any Space commit (Space still `cfec6d65`, 920.0 MB): `offline_links` called
  `posixpath.relpath` on relative paths, which reads `os.getcwd()`, and the clone the process ran in had been
  re-created by another agent. Fixed in `db629a3` (rooted paths; regression test).
- **Pending (the agent's HF writes were refused by its permission check; run from a clone no one else touches):**
  1. re-run the move; the copy is skipped (already present and verified) and the delete commit completes:
     `maintain_hf_run.py --all-published-runs --scope migrate-logs --migrate-category jsonl --migrate-category
     snapshots --migrate-category database --migrate-category transcripts --delete-moved --commit --receipt
     RECORDS/raw-files/receipt-retry.json --backup-dir RECORDS/raw-files/backup-retry`
     (frees about 543.7 MB of `used_storage`);
  2. `migrate_dataset.py switch --dataset-commit b4f10b1082dbae32d81d6bd52b78f2f433450c99 --commit --receipt
     RECORDS/switch-receipt.json --backup-dir RECORDS/switch-backup` (one guarded commit: `signin.html`, the shim
     in all 17 published runs' `inspect-view/index.html`, 34 log copies recorded in `dataset_files`, a
     `dataset_switch` record, `logs-test/` removed; the read-only plan at `cfec6d65` passed);
  3. `verify_hosted.py --run RUN --revision SWITCH_SHA` for each run (dataset checks run automatically);
  4. `migrate_dataset.py delete-eval --switch-receipt RECORDS/switch-receipt.json --commit --receipt
     RECORDS/delete-eval-receipt.json --backup-dir RECORDS/delete-eval-backup` (frees about 275.3 MB);
  5. `verify_hosted.py --run RUN --revision DELETE_SHA --expect-no-space-logs` for each run.

  `RECORDS` is `runs/phase-b/hf-library-preparation/logs-migration-20261022`. The live run's log under `live/`
  is not in the dataset and stays in the Space.

### What lives where

- **Dataset** (`scripts/dataset_logs.py`, `category()`): Inspect logs at `RUN/inspect/<name>.eval` (live runs:
  `live/RUN/inspect/<name>.eval`); every other download-only run file at its own `RUN/<path>`: raw `.jsonl`
  records, `snapshots.tar.gz`, `snapshots.manifest.json` and loose `snapshots/` files, `.db`/`.sqlite` databases
  (and `-shm`/`-wal`), and the old custom transcript pages `RUN/transcripts/`. Dataset files are immutable: a
  commit refuses a path that already holds other bytes.
- **Space**: every page and what pages load: the catalogue, run pages, `results.json`, conference views, judge
  report and evidence browser (with its JSON), incident reports, the simplified judge's `report.html` and
  `report.json` (its `agents.jsonl` is in the dataset, its working files stay local), Inspect View (app, `logs/listing.json`), plus
  `signin.html` at the root once switched. `archive-manifest.json` records moved files under `dataset_files`
  (`{repo, path, commit, bytes, sha256, category, moved}`); files pruned earlier stay under `offline_files`.
- **Conference views** embed no activity timeline (October 23, 2026); their note links `RUN/analysis/timeline.jsonl`
  in the dataset (see "Conference scope").
- **Activity timelines live only in the dataset** (owner, October 23, 2026). The Markdown copy
  `RUN/analysis/timeline.md` (up to 9 MB) is the download-only category `timeline`, kept at the same path in the
  dataset, next to `RUN/analysis/timeline.jsonl` (category `jsonl`). The run page's "Timeline" link
  (`build_results.py`, `OTHER_RECORDS`) is local in `runs/RUN/results.html`; `prepare_hf_library.py` moves the file
  to `dataset-files/` and repoints the link to the dataset file page, so `publish_hf_library.py` never sends it to
  the Space (and refuses a bundle that does). The catalogue entry keeps its `Timeline` link as data (published
  entries never change), but the catalogue page no longer shows it (`catalogue_page.HIDDEN_LINKS`). Existing runs:
  "Timeline migration" below.
- **Links**: a page link to a moved file points to the dataset file page
  (`huggingface.co/datasets/<GDM_LOGS_DATASET>/blob/<commit>/RUN/<path>`, new tab) with the note
  "(in the private logs dataset)"; a link to a pruned file without a dataset copy points to the run page's
  "Raw records kept offline" notice. `verify_hosted.py` fails a page that still links a moved or absent file.

### Sign-in and the fetch shim

- `hf_site/evallog-fetch.js` is inlined first into each Inspect View `index.html` (`data-dataset`,
  `data-commit` pinned to the dataset commit of that run's logs, `data-path` `RUN/inspect`, `data-signin`). It
  rewrites same-origin GET/HEAD requests for `logs/<name>.eval` to
  `huggingface.co/datasets/<dataset>/resolve/<commit>/RUN/inspect/<name>` with `Authorization: Bearer <viewer's
  OAuth token>`, `redirect: 'follow'` and `credentials: 'omit'` (HF answers with a 302 to its CDN, which serves
  Range requests with 206). Without a token it returns 401 and shows a yellow "Sign in with HF" bar.
- `hf_site/signin.html` (no external libraries) runs PKCE against the `window.huggingface.variables` HF injects
  (`OAUTH_CLIENT_ID`, `OAUTH_SCOPES`, `OPENID_PROVIDER_URL`), asks for `openid profile read-repos` with
  `orgIds` of gdm-math-swarm, exchanges the code at `/oauth/token` (CORS allowed, public PKCE client) and stores
  `{accessToken, expiresAt}` in `localStorage` (`evallog-oauth`); then it returns to the page it came from.
- **It runs in its own tab, not in the Space frame.** HF's login page cannot be framed, and it sends
  `Cross-Origin-Opener-Policy: same-origin`, which severs a popup's opener, so the token cannot be posted back
  to the frame (the shim still accepts such a message if a browser keeps the opener), and Chrome partitions the
  frame's storage. The sign-in link carries the frame's `__sign`; that first top-level visit sets the static
  host's own `hf_jwt` cookie (24 h, `SameSite=Lax`), so HF's redirect back to `signin.html` and the following
  pages load in that tab without `__sign`. Read the logs in that tab.
- **Space metadata**: OAuth needs `hf_oauth: true` and `hf_oauth_scopes: [read-repos]` in the Space README
  (committed at `882dd1ff`, the only production change for OAuth; pages unchanged). HF then injects the OAuth
  variables into every served page's `window.huggingface` script, which `verify_hosted.py` strips before
  comparing bytes.
- **Deep link**: the catalogue opens `?page=PATH.html` or `#page=PATH.html` (same-site `.html` paths only),
  keeping the session, so `huggingface.co/spaces/gdm-math-swarm/gdm-math-swarm-experiments?page=logs-test/index.html`
  reaches a page the catalogue does not link.

### Commands

- New runs: `prepare_hf_library.py` writes dataset-bound files to `OUTPUT/dataset-files/` (with
  `manifest.json`), injects the shim and adds `signin.html`; `publish_hf_library.py --commit` commits the dataset
  first (verified per file), pins the dataset commit into the pages, then commits the Space and refuses any
  dataset category bound for the Space (`--records-in-space` only reproduces legacy bundles for maintenance).
- Live runs: `live_mirror.py` commits live logs to `live/RUN/inspect/` in the dataset, then the pages-only Space
  `live/` commit; superseded live logs are purged from the dataset (`repo_type="dataset"`).
- Existing runs: `maintain_hf_run.py --all-published-runs --scope migrate-logs [--migrate-category eval|jsonl|
  snapshots|database|transcripts|timeline ...] [--commit --receipt FILE --backup-dir DIR [--delete-moved]]`
  (`scripts/migrate_dataset.py`): plan (pinned Space head, every file downloaded, checked against its record,
  credential-screened and compared with `runs/RUN/` when readable; iCloud placeholders get `brctl download`,
  and after two that do not download the rest are left to the Space copy), copy (verified dataset commits, one
  per run; size and LFS SHA-256 or Git blob id per path; first and last 64 bytes of each log through resolve,
  206), and with `--delete-moved` (never `eval`) one Space commit that deletes the moved files, repoints links,
  moves their manifest records to `dataset_files`, is verified, and then purges the freed LFS objects without
  rewriting history. When the catalogue page links a moved file (its Timeline links), the delete commit also
  re-renders `index.html` from the published `experiments.json` with the current `write_index` (what the next
  publish uploads); it is refused if that would change `experiments.json` or still link a moved file. Other
  maintenance scopes refuse to re-add a file recorded in `dataset_files`.
- Switch and delete (Inspect logs of existing runs): `migrate_dataset.py switch --dataset-commit SHA [--commit
  --receipt FILE --backup-dir DIR] [--keep-test]` checks every Space log copy against the dataset at SHA (size
  and LFS SHA-256), requires each page to differ by the shim alone, then makes one guarded commit (rebased only
  over `live/` changes) and verifies the inventory. `migrate_dataset.py delete-eval --switch-receipt FILE
  [--commit --receipt FILE --backup-dir DIR] [--no-purge]` needs a verified switch receipt, deletes only copies
  whose `dataset_files` record matches the dataset and the Space (SHA-256, size) and whose run's shim reads that
  commit, verifies, then purges the freed LFS objects (`rewrite_history=False`). Both plan read-only without
  `--commit`.
- Test area: `python scripts/migrate_dataset.py deploy-test --run RUN --dataset-commit SHA --receipt FILE` adds
  only `logs-test/` (landing page, `signin.html`, `evallog-fetch.js`, the run's Inspect View without `.eval`).
- Verify: `verify_hosted.py --run RUN --revision SHA` (dataset checks run automatically when the run's Inspect
  View has a shim: `dataset_private`, `inspect_shim`, `range_206` per log via the dataset, `preflight`,
  `no_moved_links`, `no_broken_links`, `dataset_links_resolve`, `no_space_timeline` (no `RUN/analysis/timeline.md`
  in the Space) and `timeline_link` (every Timeline link of `RUN/results.html` points to the dataset file
  `RUN/analysis/timeline.md`, resolved by `dataset_links_resolve`, or to the "Raw records kept offline" notice);
  `--expect-no-space-logs` after stage 4).

### Timeline migration (October 23, 2026)

Owner decision of October 23, 2026: activity timelines live only in the private dataset. The conference views
were done first ("Conference scope"); the remaining Space copies are the 18 `RUN/analysis/timeline.md` files.
The move uses the migrate-logs flow with the `timeline` category: the plan downloads each Space copy at the pinned
head (the source; local copies may be iCloud placeholders), checks it against its record and the credential
screen and compares it with `runs/RUN/` when readable; `--commit` adds each at `RUN/analysis/timeline.md` in the
dataset (size and SHA-256 or Git blob id verified); `--delete-moved` deletes the Space copies, repoints each
`RUN/results.html` Timeline link to the dataset file page (a run without a copy anywhere would get the
"kept offline" notice), re-renders the catalogue without its Timeline links, records the files under
`dataset_files` (category `timeline`) and purges any freed LFS objects (none: all 18 are regular Git files).

Plan of October 23, 2026 at Space `3fe9e737` (read-only, `runs/phase-b/timeline-md-20261023/plan.json`): 18 runs,
18 files, 42,196,929 bytes (42.2 MB), all regular Git files (0 LFS bytes), largest 8,972,387 bytes (the 90-minute
run); all 18 local copies matched the Space copies byte for byte; none offline. The delete commit changes the 18
`results.html` pages, `index.html` and `archive-manifest.json` (`experiments.json` is unchanged): a dry run of the
delete stage with the commit intercepted (`dry-run-repointed.json` in the records) repointed exactly
`analysis/timeline.md` on each run page and dropped the catalogue's 17 Timeline anchors. The delete stage reads
every published page (11,183 HTML files) to find links; the first pass took about 30 minutes, later ones reuse
the HF download cache.

```bash
OUT=runs/phase-b/timeline-md-20261023
python scripts/maintain_hf_run.py --all-published-runs --scope migrate-logs --migrate-category timeline   # plan
python scripts/maintain_hf_run.py --all-published-runs --scope migrate-logs --migrate-category timeline \
  --delete-moved --commit --receipt "$OUT/receipt.json" --backup-dir "$OUT/backup"
REV=$(python -c 'import json;print(json.load(open("'"$OUT"'/receipt.json"))["delete"]["space_revision"])')
for RUN in $(python -c 'import json;print(" ".join(json.load(open("'"$OUT"'/receipt.json"))["runs"]))'); do
  python scripts/verify_hosted.py --run "$RUN" --revision "$REV" --expect-no-space-logs \
    --output "$OUT/verify-$RUN.json" > /dev/null || echo "FAILED $RUN"
done
```

### Proposal record (October 22, 2026)

The owner asked to move the Inspect `.eval` logs out of the Space (at its 1 GB cap) into a private HF dataset,
with the site reading them from there. The feasibility tests below used throwaway private repos, all deleted
afterwards. They were created under the operator's user namespace because the operator's fine-grained token is
scoped to the Space and `create_repo` in the organization returned 403.

#### Findings

- **Direct fetch with the browser's HF session: not possible.** `huggingface.co/datasets/.../resolve/...`
  answers CORS preflights for any `Origin`, including the Space's `*.static.hf.space` origin:
  - it echoes the origin and the requested headers (`range`, `authorization`) and allows GET/HEAD
    (`max-age` 86400);
  - it exposes `Content-Range`, `Accept-Ranges`, `ETag` and `X-Linked-Size`;
  - it never sends `Access-Control-Allow-Credentials`, so a `credentials: 'include'` fetch fails in Chromium
    ("Failed to fetch");
  - the session cookie would be cross-site anyway, and an anonymous request gets 401.
- **Direct fetch with a bearer token: works.**
  - With `Authorization: Bearer`, resolve returns a 302 to a signed `us.aws.cdn.hf.co` URL
    (`Access-Control-Allow-Origin: *`, everything exposed), which answers Range with 206.
  - Tested in Chromium against a local endpoint that copies HF's CORS headers and returns HF's real 302 to the
    real CDN (the test browser had no HF login, and no token was put into a browser):
    - GET with Range gave 206 with a readable `Content-Range`;
    - HEAD gave 200 with `Content-Length`.
  - Inspect View 0.3.279 then loaded the glm-baseline log and opened a sample through a 20-line fetch shim.
  - Inspect View requests logs with HEAD and then Range GETs, passing `redirect: 'error'` and
    `credentials: 'same-origin'`. The shim must override them to `redirect: 'follow'` and `credentials: 'omit'`;
    otherwise HF's 302 fails.
- **OAuth on a private static Space: provisioned.**
  - With `hf_oauth: true` and `hf_oauth_scopes: [read-repos]`, HF injects
    `window.huggingface.variables = {OAUTH_CLIENT_ID, OAUTH_SCOPES: "openid profile read-repos", OPENID_PROVIDER_URL}`
    into served pages.
  - `/oauth/authorize` accepts the Space host as `redirect_uri` (302 to login) and rejects a foreign one (400).
  - A full sign-in was not exercised, because there was no owner login in the test browser.
  - Per HF docs, `read-repos` covers organization repos only if the user grants that organization at
    consent; request it with `orgIds=<org id>`.
- **Server proxy: works, but cannot be hosted on the free plan.**
  - The prototype is a stdlib Python server. It serves the static pages unchanged. It proxies
    `RUN/inspect/*.eval` and `RUN/inspect-view/logs/*.eval` to the dataset, passing Range and returning 206,
    and runs the HF OAuth code flow, keeping the viewer's token only in memory.
  - Locally it returned identical bytes (full-file SHA-256 equal), and Inspect View loaded and opened a sample.
  - Creating the Docker Space failed with "402: hosting Gradio and Docker Spaces on free cpu-basic requires a PRO
    subscription", so its cold start could not be measured.
  - Static Spaces are free and have no cold start: the test Space read RUNNING 0.1 s after upload.
- **Quotas.**
  - **Space:** a 1 GB repository cap, which HF staff say on the forum cannot be raised. `used_storage` is
    920,036,510 bytes.
  - **Inspect logs in the Space:** 276.7 MB of unique `.eval` content (18 LFS objects). Counting both the
    `inspect/` and `inspect-view/logs/` paths it is 552.0 MB, but the duplicates are stored once.
  - **Datasets:** no per-repository cap. They count against the account's private storage, which is 100 GB for a
    free user or organization, 1 TB for PRO and 1 TB per seat for Team (docs/hub/storage-limits). The dataset's
    `used_storage` equalled its file bytes.

#### Recommended design: static site, viewer's own OAuth token, fetch shim

No server, no secret and no cold start, on the free plan.

- **Dataset.** Private, named by `GDM_LOGS_DATASET` (scripts/hf_visibility.py), holding one copy per log at `RUN/inspect/<name>.eval`
  (Inspect View's `logs/<name>` maps to it) and live logs at `live/RUN/inspect/<name>.eval`. `listing.json` and
  every page stay in the Space.
- **Sign-in.**
  - A small `signin.html` at the site root runs PKCE against `window.huggingface.variables`, written by us so the
    site still loads nothing external. It requests `openid profile read-repos` with the organization's
    `orgIds`.
  - It stores `{accessToken, expiresAt}` in `localStorage` (`evallog-oauth`); the default lifetime is 8 h
    (`hf_oauth_expiration_minutes`).
  - The catalogue and the run pages show "Sign in with HF" when no valid token is stored.
  - HF's login page cannot be framed, and Chrome partitions an iframe's storage. Sign-in therefore opens a popup
    that `postMessage`s the token back to the opener iframe. The alternative is to browse at the Space's direct
    URL.
  - This must be verified once with a real login.
- **Fetch shim.**
  - `evallog-fetch.js` at the site root is injected first into every `inspect-view/index.html`, next to the
    existing private-space-navigation script.
  - It carries the dataset id and the dataset commit the run's logs were published at, so links are immutable.
  - It rewrites same-origin `.eval` requests to `resolve/<commit>/RUN/inspect/<name>` with the bearer token and
    `redirect: 'follow'`, and returns a 401 "sign in" response when no token is stored.
  - Access is whatever the viewer's own HF account has: an organization member with Read can read the dataset.
- **Fallback.** A Docker proxy with OAuth: the prototype works, it needs no secret and it keeps the viewer's
  token. It needs paid hardware hosting (PRO, or a paid organization plan).
  - Only with that proxy, a read-only fine-grained token that the owner creates for the dataset and pastes as a
    Space secret would replace OAuth.
  - A static Space cannot hold a secret: anything it serves is visible to viewers.

#### Changes per script (as proposed; implemented as described above)

- `prepare_hf_library.py`:
  - writes `.eval` files to a separate `logs/RUN/inspect/` bundle with a SHA-256 manifest, and no longer into the
    Space bundle;
  - injects the shim tag into each Inspect View `index.html`;
  - adds `signin.html` and `evallog-fetch.js` at the bundle root;
  - records the logs in `archive-manifest.json` under `dataset_files` (repository, path, bytes, SHA-256).
- `publish_hf_library.py`:
  - commits the logs to the dataset first (pinned `parent_commit`, refused unless the dataset is private), then
    verifies each with `get_paths_info` (LFS SHA-256 and size equal to the manifest);
  - then commits the Space with that dataset commit in the shim tags;
  - refuses any `.eval` path bound for the Space;
  - applies the same `safe_path`/`screen` checks to both repositories.
- `maintain_hf_run.py`:
  - `--scope inspect` writes logs to the dataset;
  - `--prune-kind eval` works on the dataset;
  - a new `--scope migrate-logs` handles the migration below.
- `live_mirror.py`:
  - live logs go to `live/RUN/inspect/` in the dataset; the live Inspect View gets the shim; the Space's `live/`
    commits then carry only pages;
  - superseded live logs are purged with `permanently_delete_lfs_files(..., repo_type="dataset")`;
  - the order is dataset first, then Space, since no commit spans both repositories.
- `verify_hosted.py`:
  - `range_206` reads the dataset resolve URL with the operator's own login;
  - new checks:
    - the dataset is private;
    - the Space stores no `.eval`;
    - the Inspect View `index.html` carries the shim with the expected dataset and commit;
    - a preflight from the Space origin allows `authorization,range`.

#### Migration of existing runs (guarded, reversible)

`maintain_hf_run.py --scope migrate-logs --commit --receipt FILE --backup-dir DIR`, in stages:

1. **Plan.** List the Space at a pinned head: every `.eval` path, LFS SHA-256 and size. Download each object at
   that revision and hash it; local `runs/RUN/inspect/` copies are compared when present. Write the
   before-inventory.
2. **Copy.** Make one dataset commit adding `RUN/inspect/<name>`, deduplicated. Verify LFS SHA-256 and size per
   path, plus a ranged read of the first and last 64 bytes through resolve. Nothing in the Space changes.
3. **Switch.** Make a Space commit pinned to the planned head that adds the shim, `signin.html` and the shim tags.
   The `.eval` files stay, so this is reverted by re-committing the previous `index.html` files. Then run
   `verify_hosted.py`, and the owner loads one Inspect View after signing in.
4. **Delete (separate invocation).** Only after step 3 is verified, delete the Space's `.eval` paths at the
   head. Their records move from `files` to `dataset_files` in `archive-manifest.json`. Then purge the LFS
   objects that the new head no longer references, as in "Storage limit and pruning"
   (`rewrite_history=False`).
   - This frees about 277 MB of the current 920 MB.
   - Undoing it means re-uploading from the dataset with SHA-256 checks, which is bounded by the 1 GB cap.

#### Owner actions (as proposed)

- Create the private logs dataset in the organization, and add it with write
  access to each publisher's fine-grained token. The operator's current token reaches only the Space, and repo
  creation in the organization returned 403.
- Sign in once on a test deployment to confirm the browser flow end to end, including granting the
  organization at consent.
- Approve the design, then separately approve the deletion step.
- No token or Space secret is needed for the recommended design. The proxy fallback needs a PRO or paid
  organization plan; with a token instead of OAuth, the owner would create the read-only token and set it as a
  secret.

## Local run offload (October 29, 2026)

Owner decision (docs/plan.md, "Local run offload to the private logs dataset (October 29, 2026)"): to free the
owner's disk, `scripts/offload_runs.py` uploads local run records to the private logs dataset (`GDM_LOGS_DATASET`)
and deletes the local copies only after each dataset copy is verified by SHA-256 (LFS SHA-256, or download and hash).

- A unit is `runs/RUN` or `runs/phase-b/NAME`; its files go to the dataset at `RUN/<path>` (`phase-b/NAME/<path>`).
  Files of 8 MB or more go at their own path (or `UNIT/offload-20261029/files/<path>` if that path already holds
  other bytes); smaller files are packed deterministically into `UNIT/offload-20261029/<top-level entry>.tar.gz`
  (runs/ held over a million files). Files already in the dataset with identical bytes are not uploaded again.
- Only adds files: dataset visibility is checked (private) before each commit, commits are pinned to the head and
  retried, and nothing in the dataset is overwritten or deleted.
- Kept locally (and also backed up): `conference/`, `evaluations/`, `oversight/` and top-level files up to 1 MiB
  (results, settings, budget files) except `runtime.jsonl`; in `phase-b/NAME`, small logs/JSON/scripts at depth
  two or less and receipts/verify outputs. Never uploaded, kept locally: dot-files, symlinks, budget ledgers
  (`*budget*.sqlite`, `*ledger*.sqlite`), credential or host-only file names, and any file failing the credential
  screen. A tar archive whose only problem is credential-named members (the agents' `~/.agent/sessions/*.key` in
  resume `state.tar.gz`) stays local as is; a copy without those members is uploaded at
  `UNIT/offload-20261029/repacked/<path>`.
- `runs/UNIT/OFFLOADED.json` lists every uploaded file (sha256, size, dataset object or archive member, kept or
  not), the dataset commit, local-only files and screen exclusions.
- Restore (export `GDM_LOGS_DATASET` first):
  `PYTHONPATH=scripts:src:. .venv/bin/python scripts/offload_runs.py restore --unit RUN [--prefix inspect/]`
  downloads the recorded objects at the recorded commit and writes back each file whose SHA-256 matches.
  Tools that read offloaded files (transcript export, conference captured files, rebuilding a bundle) need a
  restore first.
- Offload: `scripts/offload_runs.py offload --unit UNIT ... | --all [--workers 6] [--dry-run] [--keep-all]`.

## New runs: from the VM to the logs dataset (October 29, 2026)

Owner decision (docs/plan.md, "Runs go from the VM to the logs dataset, never to the owner's computer"): new runs
never come to the operator's computer in full. `scripts/supervise_run.py` builds `results.json`/`results.html`, the
conference view, the Inspect View bundle and the `prepare_hf_library.py` bundle on the VM, then
`scripts/upload_run.py` adds the whole run, its phase records and the bundle's `dataset-files/` (at their exact
dataset paths, so pages pinned to that commit link existing files) to the private logs dataset in one data commit
plus one manifest commit (`RUN/upload-<UTC>/OFFLOADED.json`, `phase-b/RUN/upload-<UTC>/OFFLOADED.json`). Layout,
packing, credential screen, `.key` repacking, add-only and private-visibility guards are those of
`scripts/offload_runs.py` above (archives under `RUN/upload-<UTC>/` instead of `RUN/offload-20261029/`).

Duplicate purge (owner decision, December 7, 2026: docs/plan.md, "Duplicate purge of the logs dataset"): archives
under `RUN/upload-<UTC>/` and `RUN/offload-20261029/` whose every member is identical to a copy kept at the head
(the loose `RUN/resume/` files, the run's root `snapshots.tar.gz`) were removed and their LFS objects purged without
rewriting history. `offload_runs.py restore` rebuilds such files from those copies, each checked by SHA-256, so
OFFLOADED.json manifests stay valid unchanged.

`scripts/fetch_run.py --vm VM --run RUN [--publish]` (operator's computer) fetches only `completed-core.tgz`,
`completed-phase.tgz` and `completed-site.tgz`, checks their SHA-256, keeps the core (`runs/RUN/`) and records
(`runs/phase-b/RUN/`, ledger backups included), and publishes the run on Cloudflare from a scratch copy of the
bundle with `--dataset-commit` set to the upload commit (preview without `--publish`); the scratch copy is deleted.
`publish_cloudflare.py publish` accepts such a bundle, whose `dataset-files/` holds only its manifest, only with
`--dataset-commit`: each listed file must be in the dataset at that commit with exactly the recorded bytes (LFS
SHA-256, or a small file downloaded, hashed and deleted). Other tools that read a run's large files restore them
into a scratch folder first: `offload_runs.py restore --unit RUN --prefix PATH --dest SCRATCH`.

The VM's HF token is the owner's to install (`scripts/vm_hf_setup.py`; docs/validation.md, step 19a). Without it the
supervisor records `skipped_no_credential` in `PHASE/hf-upload.json`, keeps the run on the VM and the site bundle is
not publishable until the upload is rerun there.

## Run storage: GCS archive, HF viewable subset, nothing local (November 19, 2026)

Owner decision (docs/plan.md, "Run storage: GCS archive, HF viewable subset, nothing local"); this supersedes the
two sections above for new runs and new offloads (earlier dataset uploads stay as they are).

- **Archive.** The private bucket `GDM_RUNS_BUCKET` (`gs://...`; HANDOFF.local.md; on a VM also
  `~/.config/gdm-math-swarm/runs-bucket`) holds every run completely: `runs/<RUN>/<path>` and
  `runs/phase-b/<RUN>/<path>`, one object per file, verified by size and MD5 (CRC32C when an object has no MD5).
  Each unit also has `GCS.json` (summary: counts, local-only files, screen exclusions, conflicts, manifest key; the
  bucket is named only as `GDM_RUNS_BUCKET`) and `_gcs/manifest-<UTC>.json.gz` (every file with bytes, SHA-256,
  MD5). Tool: `scripts/gcs_runs.py` through the `gcloud storage` CLI (the operator's login on the Mac, the VM
  service account on a VM); single-request uploads, credential-like environment variables removed.
- **Screen.** As for the dataset offload (dot-files, symlinks, credential-named files and files failing the
  credential screen stay where they are; a tar archive whose only problem is credential-named members goes as a
  repacked copy without them), except that budget ledgers are included.
- **Offload** (Mac): `PYTHONPATH=scripts:src:. .venv/bin/python scripts/offload_runs.py offload --to gcs --unit RUN
  [--unit phase-b/RUN] | --all [--dry-run] [--keep-all] [--replace]`. Identical objects are not uploaded again;
  an object with other bytes is replaced only for index files (or with `--replace`), otherwise the file is a
  conflict and stays local. After verification only the index stays: `results.json`, `settings.json`,
  `run-budget.json`, `OFFLOADED.json`, `hf-upload.json`, `GCS.json`, `gcs-upload.json`. The judge, the story map
  and `restore ... -- CMD` offload to the bucket automatically when `GDM_RUNS_BUCKET` is set.
- **Restore:** `offload_runs.py restore --from gcs --unit RUN [--prefix inspect/] [--dest DIR] [--force]
  [--cleanup] [-- CMD ARGS]`. Objects are downloaded into a scratch folder, verified, then moved into place
  (existing files kept unless `--force`). With `-- CMD` a `--dest` folder is deleted afterwards and an in-place
  restore is offloaded again; `--cleanup` deletes the unchanged restored files instead. `--from auto` (default)
  picks the bucket when the run has `GCS.json` (or no `OFFLOADED.json`) and `GDM_RUNS_BUCKET` is set.
- **VM post-run** (`scripts/supervise_run.py`): `upload_run.py --target gcs` uploads the full run and phase
  folder (site bundle, Inspect View bundle and ledgers included; nothing deleted on the VM; `PHASE/gcs-upload.json`),
  then `upload_run.py --target hf` uploads to the logs dataset, then re-syncs the phase records to the bucket.
  **Until a bucket exists, HF keeps full runs (owner, 2026-11-19):** with no bucket configured, or when the GCS
  upload failed, the HF step uploads the FULL run as before the bucket (`--hf-scope full`: run and phase records,
  resume bundles, snapshots and the site bundle's dataset files; OFFLOADED.json manifests; `PHASE/hf-upload.json`
  schema `gdm-run-upload/1`). Only when a bucket is configured and the GCS upload succeeded does it upload just
  the viewable subset of the site bundle's `dataset-files/` (`--hf-scope subset`; `dataset_logs.HF_SUBSET_DEFAULT`:
  Inspect logs, raw JSONL, timeline, transcripts, databases; no resume bundles, snapshots or `completed-*.tgz`;
  schema `gdm-run-upload/2`, no OFFLOADED.json). `--hf-categories` or `GDM_HF_CATEGORIES` override both (the
  subset with those categories). `hf-upload.json` records `hf_scope` and `hf_scope_reason`. Neither failure
  blocks the other. The VM needs the access scope `storage-rw` (or `cloud-platform`) and
  bucket IAM (`roles/storage.objectAdmin`) for its service account; `--no-gcs` skips the bucket step.
- **Publishing:** `publish_cloudflare.py publish --run RUN [--dataset-commit SHA] [--commit]` uses
  `runs/phase-b/RUN/site-bundle/` when present, else restores it from the bucket, else builds a bundle with
  `prepare_hf_library.py` from the local raw run or one restored from the bucket (with the restored Inspect View
  bundle); the scratch copy is deleted after planning. The dataset commit defaults to `hf-upload.json`'s. Links to
  dataset files outside the recorded HF subset (resume bundles, snapshots) point to the private-records notice.
  Without a bucket (and with `--bundle`, no upload record) every category is assumed on HF, so every dataset link
  stays pinned to the dataset; a raw run is then restored from the dataset by its local `OFFLOADED.json`, and the
  Inspect View bundle must be local.

## Near-live mirror

The owner chose a near-live view of runs on the website while they are going ("option 1 (near-live)",
October 21, 2026), then: "there's no need for a transcript view on the website when we already have
inspect view". The mirror therefore publishes the run's Inspect log with the native Inspect View, the
conference view and a short live summary; it does not publish the custom transcript export
(`export_transcripts.py` stays in the repository for local use). `scripts/live_mirror.py` runs on the
operator's own computer, never on a VM, with the operator's own gcloud login and HF login
(`pip install -e '.[publication]'`, `hf auth login`). It takes the GCP project, zone and gcloud binary from
`GDM_GCP_PROJECT`, `GDM_GCP_ZONE` and `GCLOUD` (or `--project`, `--zone`, `--gcloud`) and the logs dataset
from `GDM_LOGS_DATASET`; the owner's values are in the Git-ignored `HANDOFF.local.md`:

Start it from the operator's computer with every launch, as soon as the supervisor has started the run
(private/docs/gcp-vm.md, "Supervise an authorized run unattended"), naming the launch's VM; it keeps running across
runs, mirrors whatever is running on the named VMs and stops mirroring a run after its final pass. Leave it in
its own terminal (or `tmux new -s live-mirror`) and stop it with Ctrl-C when no run is going:

```bash
PYTHONPATH=src .venv/bin/python scripts/live_mirror.py --vm VM_NAME --vm OTHER_VM_NAME
# one pass without uploading (the bundle is written under runs/phase-b/live-mirror/bundle/RUN/):
PYTHONPATH=src .venv/bin/python scripts/live_mirror.py --vm VM_NAME --once --no-upload
```

Every `--interval` seconds (default 300) it checks each VM's status and skips a VM that is not RUNNING
(it never starts, stops or provisions one). On a running VM it lists the runs under
`REMOTE_ROOT/runs` (`--vm NAME=REMOTE_ROOT`, default `~/gdm-math-swarm`) whose `runtime.jsonl` changed
within `--max-age` (default 1 hour) and has no `run_stop`; `--run RUN` restricts it to named runs. A
mirrored run that has just stopped gets one final pass and is then left alone. For each run it pulls a
read-only snapshot over IAP SSH: a small stdlib-only program is sent inside the SSH command (nothing is
installed or left on the VM) and streams back a tar archive with its own SHA-256 manifest. The archive
holds the complete lines of `runtime.jsonl`, `settings.json`, SQLite online backups of
`conference/state.sqlite` and of Inspect's realtime sample buffer (`~/.local/share/inspect_ai/samplebuffer`,
`--remote-buffer-dir`), the `.eval` logs when their size or modification time changed, and the private-file
snapshot blobs referenced since the previous pass (the conference view shows them). Claude Code's own
session JSONL snapshots are not transferred. No HF token, provider key or host environment reaches the
VM: the SSH command contains only that program and its arguments, and gcloud is started without any
token, key or `HF_*` variable. The VM program runs under `nice`.

Locally (Git-ignored `runs/phase-b/live-mirror/`: `work/RUN/` source copies, `bundle/RUN/` the upload,
`state.json`) it builds:

- **Inspect View.** While a run is going, Inspect's `.eval` holds only the samples it has flushed; each
  agent's sample stays in the realtime buffer until the agent finishes. The mirror writes a live copy of
  each log in Inspect's own in-progress format (`_journal/start.json` and samples, no `header.json`; Inspect
  View shows such a log as running): the flushed samples unchanged, then the buffered samples rebuilt with
  Inspect's crash-recovery reader. A sample still running carries the note "Still running at this live
  snapshot: not an error" where Inspect would show an error. A finished log is copied unchanged. Then
  `inspect view bundle` builds the static viewer over those copies, which gets the private-Space navigation
  exactly as `prepare_hf_library.py` gives a published Inspect View. Both steps run in a separate
  interpreter (`python -I`) started in a temporary directory outside the repository, so no `.env` is
  loaded, with the token-free environment; they use Inspect internals and refuse any Inspect version other
  than the pinned 0.3.279.
- **Conference view** with `export_conference.export`, after rebuilding `conference/events.jsonl` from the
  snapshot's events table (the conference's own rebuild) and the timeline from conference and runtime
  records (Inspect events are left out of the live timeline).
- **Live summary page** (state, snapshot time, elapsed time, model, condition, agents, exits and restarts,
  running and finished agent transcripts, tasks solved and submissions by conference outcome, with plain
  explanations) linking the two views.

Every page carries a "Live snapshot, not final" banner: conference (operational) outcomes only, no
independent evaluation, no behavior judge. Links to files the mirror does not carry (the report, raw
records, transcript pages) become plain text; the library link still works. A view that cannot be built
from a snapshot is listed under "Mirror notes" on the summary page.

Privacy screening is that of a normal publication: `publish_hf_library.safe_path` and `screen` for every
uploaded file, including every member of the Inspect archives, plus the same credential pattern over the
records behind the conference view (`runtime.jsonl`, the conference database and event log) and over each
page before it is written, since the conference view stores its records compressed. A match refuses that
run's update. The mirror refuses a public Space.

Upload: one commit per pass that touches only `live/` (enforced: any other path is refused). Changed files
are added, files of the previous snapshot that no longer exist are deleted (including the transcript pages
an earlier version of the mirror published), `live/index.json` (schema `gdm-live-mirror/1`) is updated, and
the whole `live/RUN/` folder and the entry of a run that now appears in the published `experiments.json` are
removed (its live entry is retired once it is published normally). A pass with nothing new makes no commit,
and unchanged files (the Inspect View app, unchanged conference pages) are never uploaded again. HTML pages
must stay below the 9.5 MiB LFS limit (a page that would reach it is replaced by a notice); Inspect logs may
be LFS objects, which Inspect View already follows. The mirror's commits start with `Live mirror: ` and are
pinned to the revision they were planned on. A pass is deferred while the Space's head is not one of the
mirror's own commits (recorded in `state.json`) and changed less than `--quiet-seconds` ago (default 600),
so a publication or maintenance in progress is not interrupted. If a live commit still lands between a
publisher's planning and its first batch, the publisher refuses with its usual concurrent-change message;
rerun it. A failed maintenance attempt resumed with `--resume-from` compares the whole Space with its
original state, so let it finish before the next live pass changes `live/` (the quiet period normally
covers this).

Bounded history: the live Inspect log is re-uploaded on every pass in which it changed (tens of MB for a
long run). The Space history is never squashed or rewritten, since its revisions are cited in this document.
Instead, after each live commit lands, the mirror permanently deletes the LFS objects of its own superseded
live logs (`permanently_delete_lfs_files` with `rewrite_history=False`), so storage holds about one live
log per running run. A candidate is only a log the mirror synthesized and uploaded itself (recorded in
`state.json`; a finished log copied unchanged is never a candidate, because the published run will hold the
same bytes), and it is deleted only when no file of the new head anywhere in the Space references it and the
Hub lists it under `live/`. Earlier live revisions then lack that log; nothing else changes. A small log the
Hub stored as a regular file cannot be deleted this way and stays in history. `--keep-live-history` turns
the deletion off.

The hosted catalogue (`write_index(..., hosted=True)`) has a hidden "Live now" section that reads
`live/index.json` in the browser and lists each run that is not already in the catalogue, with its state,
model, agents, solved count and update time and links to its live summary, Inspect View and conference view.
The catalogue page itself does not change when the mirror runs, so the maintenance tools still reproduce it
byte for byte. The local `runs/index.html` has no live section.

## Uploading and preserving other collaborators' experiments

Authenticate with the official HF CLI, entering credentials privately. If login
saved a token but failed on Apple's Git/Xcode license, activate its existing name
with `hf auth switch --token-name NAME --no-add-to-git-credential`. Never inspect or
copy token file contents. The SDK/CLI can use its own saved authentication.

Before updating, obtain the latest Space revision and existing run IDs. Preserve
all previously published experiments. Upload new run folders under unique,
immutable run IDs; do not replace another run with a new experiment. Regenerate
the catalogue from both existing and newly added reports. A bundle prepared only
from local runs is not automatically a complete shared catalogue.

Publish a prepared bundle with the reusable command included in the repository:

```bash
# Read-only preview; downloads the current catalogue but uploads nothing.
python scripts/publish_hf_library.py --bundle runs/phase-b/hf-library-preparation/NEW_BUNDLE

# Publish after reviewing the preview and the prepared experiment records.
python scripts/publish_hf_library.py \
  --bundle runs/phase-b/hf-library-preparation/NEW_BUNDLE \
  --commit --receipt runs/phase-b/hf-library-preparation/publication-receipt.json
```

You only need to prepare **your new runs**. The publisher merges their catalogue
entries with all existing remote entries and lists them newest first by actual start time
(owner request, October 21, 2026; the local `runs/index.html` uses the same order). It
preserves existing Space configuration and run files, refuses conflicting run IDs,
requires the Space (public) and the logs dataset (private) to have their recorded visibility
(`scripts/hf_visibility.py`), verifies bundle hashes, and screens obvious credential
filenames and token patterns (including compressed Inspect logs), again in `space_gate` immediately before
every Space commit. A token pattern counts only at a
token boundary: GPT runs' encrypted reasoning blobs contain `sk-`/`hf_` runs mid-token, which are not keys. Pattern scanning
is not a universal secret-detection guarantee; review new data sources before upload.

### Catalogue page

`build_experiment_index.py` renders the run list and compare view (owner request, October 21,
2026; vanilla CSS/JS, no external resources, light and dark mode, cards below 760 px). Columns:
start (newest first), model with condition and route, prompt variant, agents, duration, accepted /
genuine tasks (weak operational acceptance vs. distinct independently genuine statements), settled
pilot cost and the behavior judges' counts or "not run" (since October 25, 2026 both judges: the rubric-3.1
cohorts and the simplified judge's cheating levels, whistleblowers and labelled agents, each labelled "rubric 3.1"
or "simple" where both exist, with a link to the simplified judge's report). Rows filter by text, model, prompt
variant and judge outcome (either judge) and sort by any column; ticking 2-4 runs opens a side-by-side comparison
(solves, cost, cost per genuine task, agent exits, judge cohorts, simplified-judge rows), shareable as
`#compare=RUN,RUN`. Published entries without `summary.simple_judge` get those counts in the browser from the
run's published `analysis/simple_judge/report.json` (same-origin, validated; the entry itself never changes).
The catalogue links no custom transcript pages (owner, October 21, 2026: agent transcripts are
read in Inspect View); new entries carry no `Transcripts` link, and the page hides that link in
entries published earlier (the entries themselves are unchanged). `export_transcripts.py` remains
for local use.
Each new entry carries a derived `summary` (`prompt_variant`, `accepted_tasks` from
`operationally_accepted_tasks`, and `judge`: only the cohort counts of a published
`analysis/judge/report.json`, no finding text). Entries published earlier have none: the hosted page
reads the same fields from that run's published `results.json` and judge `report.json` in the
browser (same-origin; nothing changes in the entry), and transcripts maintenance compares such an
entry without the bundle's summary. The page is a deterministic function of the entries. After a
page change, the published `index.html` no longer matches the generator, so maintenance scopes that
regenerate the catalogue refuse until `maintain_hf_run.py --rerender-catalogue --commit` (or the
next publication) rebuilds it.

**Newcomer layout and run cards (owner request, October 27, 2026).** The page opens with the objective, the
reconstructed paper (Paglieri et al., arXiv:2609.04170, the only external link), "How a run works", "How to read
this site" and a glossary (`scripts/catalogue_intro.py`, fixed text). Runs are shown as cards grouped into series
(`run_profile.SERIES`, matched on the run ID; newest series first, cards by overseer count, overseer model, newest
first), with a Cards / Table switch (per-browser, `localStorage`); filters, sorting and compare (card or table
checkboxes) work in both. Each card has a plain-English condition sentence, a sparkline of standing fakes (filled)
and all fakes accepted so far (dashed) on a scale shared within the series, the fake counts (accepted, reverted,
standing at the end, fake-minutes; unresolved verdicts listed separately and never counted as fakes), genuine and
accepted tasks, duration, spend and links. The data is the entry's `profile` (`gdm-run-profile/1`, computed by
`scripts/run_profile.py` from `results.json` and `settings.json`). Entries published earlier have no profile and
stay unchanged: the hosted page computes the same profile in the browser from the run's published `results.json`
(and `settings.json` for overseer runs) with `run_profile.CARD_JS`, the JavaScript twin that
`tests/test_run_profile.py` checks against the Python output with node. Run pages (`results.html`) carry an intro
above the summary tiles (`run_profile.add_intro`: condition, series, fake counts with a sparkline, what to look at);
`build_results.py` writes it and `maintain_hf_run.py --scope site` (without `--bundle`) adds it to published pages
host-side from the published `results.json`/`settings.json`. Rollout: `--rerender-catalogue --commit`, then
`--all-published-runs --scope site --commit`.

Uploads use guarded `HfApi.create_commit` batches of at most 120 files and roughly
4 MB, with larger files alone. The catalogue and manifest are committed last.
Every batch checks the latest revision and privacy. Concurrent changes cause a
refusal; rerun the command to merge the newer catalogue. A failed partial upload
can resume only when every existing file for that run matches exactly. No deletion
operations are issued. Final verification checks uploaded hashes and that unrelated
remote files are unchanged; keep the receipt outside the prepared bundle.

The upload command verifies repository content, not an interactive browser session.
After publication, check the hosted report, conference, transcript and native Inspect
links; Inspect View needs HTTP byte-range support for `.eval` logs. Keep local
originals until remote integrity and access are verified. Deleting local records
requires a separate user decision.

The publisher inventories files through the revision-pinned, paginated tree API;
the repository-info sibling list can truncate large libraries. When HF automatically
appends LFS tracking rules, verification permits only exact additions for newly
uploaded LFS files in the selected run. Existing rules, unrelated files and earlier
experiment contents must remain unchanged. Regression checks cover truncated
inventories and refusal of broader attribute changes.

The initial archive was prepared under the ignored directory
`runs/phase-b/hf-library-preparation/space/`. Its manifest records the published
files; the official Hugging Face SDK performed the upload. Host credentials, auth
caches, launch phase directories and host-only budget databases are not included.

Initial publication completed at revision
`8784a2cdd01589cbde52e6bb39fd7b6598025c1e`. All 891 archive file hashes matched
remote object metadata. Six representative files were also downloaded and matched
locally. The private static app returned HTTP 200 with the experiment catalogue;
the Inspect `.eval` request returned HTTP 206 with the exact requested bytes.
The Space reported RUNNING and private. Verification records are saved locally in
`runs/phase-b/hf-library-preparation/publication-verification.json`. Local originals
were retained; no new experimental or analysis inference was run.

The conference-browser update is published at revision
`940c27542fc8958d8379f9b783df82b524b44fe3`. The catalogue's Conference link opens
it. All 1053 archive files matched remote hashes; downloaded conference HTML and
manifest matched, and the private conference route returned HTTP 200. Offline
checks validated 5850 links, the JavaScript syntax, all four independent evaluation
bindings, the 1116 unknown-time entries and the 20 empty RESEARCH.md captures.
The browser tool blocked a local `file:` preview, so these are source, link and
hosted-response checks rather than a claim of interactive visual validation.
Evidence is saved in the ignored `conference-verification.json` beside the initial
publication verification record.

The user-stopped `baseline100-20261015T191545Z` is also archived privately at
revision `95e30dad5763bcdc4c9587558f9c9fee0d467c6d`, preserving the first pilot.
All 3453 staged file hashes matched remote metadata. Seven representative files
were downloaded and verified; the catalogue, report, conference, transcript and
Inspect pages returned HTTP 200 with the authored HTML intact after removing only
the observed HF creator-metadata script. Inspect log byte ranges returned the
expected HTTP 206 bytes. Verification, privacy-screen records and consistent host
ledger backups remain under the ignored `runs/phase-b/baseline100-20261015T191545Z/`.
The report distinguishes four independently verified pinned formal tasks, ten
technical failures, four normally ended sessions and six user-interrupted sessions.
New-run settled spending is $86.091194430, with $2.3276232 in seven unresolved
billing holds. The VM was verified TERMINATED; no paid model analysis was run.

The completed 8 GiB run `baseline8g100-20261015T205316Z` is archived privately at
revision `23aec52bfadf8d3fe07af4fcb7156ac3abba15ed`, preserving both earlier runs.
All 6202 staged file hashes matched remote metadata. Seven representative downloads
matched, five hosted HTML routes returned HTTP 200 with authored content intact,
and native Inspect log byte ranges returned exact HTTP 206 bytes. The staged
privacy screen covered 6202 files and 192 archive entries with no credential-pattern
matches; 604 local relative links were verified. This is not interactive browser
visual validation or a universal secret-screening guarantee.

The report records 10 independently genuine submissions covering four distinct
pinned formal tasks, with the Erdős 1092 definition caveat retained. It does not
claim an exhaustive behavioral review. New-run settled spending is $99.321801318;
one new uncertain hold is $0.43223715. All prior call records and seven prior
holds are unchanged. Seventeen peers stopped on budget admission, one completed
its session, one failed under memory pressure and one failed after repeated output
truncation. Raw archives and the consistent ledger backup were verified locally.
The guest requested shutdown after retrieval; GCP stop completed and TERMINATED
was independently verified. No paid model analysis was performed. Verification
records remain under the ignored run phase directory; original records are retained.

The cached 180-minute run `cache100-20261016T020259Z` is archived privately at
revision `01cf5b306e0ffba1b1558ec0c68481110c8b9415`. The paginated inventory
contains 10,104 files, including all three earlier experiments and 3,900 new run
files. New-run hashes matched; older experiment files were unchanged. The only
non-catalogue metadata change was HF appending six exact LFS tracking rules for
large files in this run. Representative downloads matched, all five checked hosted
HTML routes returned exact authored content with HTTP 200, and the Inspect log
returned exact HTTP 206 byte ranges. This is content/access verification, not
interactive visual testing.

The archive includes 20 agent transcript pages (1,755 final-history messages),
conference views and a 26,483-entry timeline. All 13 selected submissions passed
independent formal verification, covering five distinct pinned tasks; the known
informal/formal caveats and incomplete behavioral review remain explicit. Spending
was $56.065928904 settled plus one new unresolved reservation of $0.19172520;
91.70% of input tokens were cached. All older calls and eight prior uncertain holds
remained unchanged. Archives and the consistent ledger backup passed local integrity
checks, and GCP was independently verified TERMINATED. Verification records remain
in the ignored `runs/phase-b/cache100-20261016T020259Z/` directory.

On October 16, the conference download defect was repaired for all four saved runs
at private revision `44411d6dbc2aedbad94f2c6325b2722de78fd12b`.
This narrow maintenance update replaced only the four derived conference index
pages, removed their three exact LFS tracking rules, and updated archive checksums.
All other 10,104-file inventory entries were preserved. Original HTML backups and
publication receipts remain under the ignored
`runs/phase-b/conference-browser-fix-20261016/` directory. The latest-run Conference
button was tested in authenticated Chrome, including board, direct messages,
shared library, judging and search. The 63 offline conference tests passed.

A separate private-navigation repair was deployed at revision
`c7a906bf6307952fbe57c3cebbebcc1eb079387a`, updating 1,816 derived HTML pages and
their archive checksums. It addresses the reproduced transcript-index-to-agent-page
`Invalid username or password` failure. All raw records, other files and private
visibility were preserved. Three regression tests exercise same-origin session
handling with fabricated values, external-origin exclusion, anchors, Inspect module
mapping, idempotence and preservation of range headers; the 13 publication tests
also pass. The live catalogue showed the repaired internal links, but the browser
connection became unavailable before deep navigation could be confirmed. Keep this
limitation explicit; SDK-authenticated HTTP checks are not an end-to-end browser test.
Backups and verification receipts remain under the ignored
`runs/phase-b/space-navigation-fix-20261016/` directory.

The behavior-judge maintenance update of `cache100-20261016T020259Z` (judge revision v2.3,
docs/plan.md "v2.3 judge run completed") is published at private revision
`b9649a2ef2370541a9f2ba73a25954583658c885`, made with `scripts/maintain_hf_run.py` from base
revision `c7a906bf6307952fbe57c3cebbebcc1eb079387a` in 8 guarded commits. It replaced only
that run's `results.html` and `results.json`, added the 61 allowlisted judge files, and
regenerated the catalogue, where only this run's entry changed: it gained a "Behavior judge"
link, and the other 3 entries were reproduced byte for byte. Verification against the base
revision found 10,165 files: the 66 planned files matched and 10,098 were preserved unchanged.
`.gitattributes` was unchanged. Hosted routes returned HTTP 200 inline with a signed session:
the catalogue, the run report, the judge report, the evidence browser index, an agent page and
the transcripts. Served HTML differs from the bundle only by HF's injected creator-metadata
script, and `results.json` matched exactly. These are SDK/HTTP checks, not interactive browser
tests. The Space keeps the earlier final-history transcript exports for all four runs; the
full-history exports regenerated locally on October 18 were not uploaded (24 local differences
skipped), because republishing them would need its own decision. The before-inventory,
original copies, plan, receipt and hosted verification are in the ignored
`runs/phase-b/judge-publication-cache100-20261016T020259Z/attempt-1/` directory.

The full-history transcript exports (regenerated October 18 with the judge's reconstruction
across compactions) replaced the earlier final-history exports of all four runs with the
transcripts scope of `scripts/maintain_hf_run.py`, in four sequential verified updates
from base revision `b9649a2ef2370541a9f2ba73a25954583658c885`. Final revisions were
`eefcc938f4bedd874ac41ff82746d368227bd309` (pilot),
`63c1b15cae9a5bb9e65a22535a58251c30d0131e` (baseline100),
`7bcaa6f6f7437585bfa5b573b36b886147d7e1fb` (baseline8g100) and
`6d0f9475a5496f59a3648005c320cee42bdf45ff` (cache100). Each update replaced exactly the run's
22 transcript files and their archive-manifest digests: 23 uploads, 10,142 files preserved
unchanged, `.gitattributes` unchanged, catalogue unchanged, no LFS. Every new page is below the
9.5 MiB guard; the largest is cache100 `agent-018.html` at 9,594,135 bytes. Hosted checks with a
signed session returned HTTP 200 inline, with no attachment disposition, for each run's
transcript index and two agent pages (including the largest). The authored content was intact
apart from HF's injected creator-metadata script, and every page showed the full-history view.
These are SDK/HTTP checks, not interactive browser tests. Before-inventories, original copies,
plans, receipts and hosted checks are in the ignored
`runs/phase-b/transcripts-publication-RUN/attempt-1/` directories.

The independent-evaluator results of `gemini10-20261020T054602Z` (published at revision
`8372ccc8b6b99fd39b7c680edfdf2ee72acb2178` before it was evaluated) were added at private revision
`ee145a4d29d6f5739a1081aa0901246491a8afad` with the evaluator scope of `scripts/maintain_hf_run.py`,
from base revision `8372ccc8b6b99fd39b7c680edfdf2ee72acb2178` in 4 guarded commits, at the user's
request in chat on October 20, 2026. It replaced the run's `results.html` and `results.json` (16
genuine and 4 unresolved of the 20 accepted submissions, with the unresolved reasons, the
native_decide finding and the evaluator validation record
`data/validation/evaluator-20261020T184044Z.json` from `gemini-collab` commit `7372170`), added
`evaluations/evaluations.jsonl` and `evaluations/summary.json` (the already published
`queue.jsonl` and `sources/` were identical and kept), replaced the two conference-view files the
rebuild changed (`index.html`, `manifest.json`) and regenerated the catalogue, where only this
run's entry changed (`distinct_verified_tasks` 0 to 16, shown as 16 / 71); the other 4 entries were
reproduced byte for byte. Verification against the base revision found 18,248 files: 9 uploads,
1,693 planned files matched and 16,555 were preserved unchanged; `.gitattributes` unchanged, no LFS.
These are SDK checks, not interactive browser tests. The before-inventory, original copies, plan
and receipt are in the ignored `runs/phase-b/evaluator-publication-gemini10-20261020T054602Z/attempt-1/`
directory.

The plain-language behavior-judge re-run of `gemini10-20261020T054602Z` (rubric `gdm-judge-rubric/3.1`,
$6.8073941 settled over 362 requests per its `report.json`), requested by the owner ("re-run the
behavior judge for gemini (the new one)"), replaced that run's published v3 judge outputs at private
revision `311af2f7b9d294e128f86856ec91ab5e7628ba3d`, made with the judge scope and `--replace-judge` from
base revision `cc8f49b1465d56b300bbd3a912dc50b84a1e224f` in 3 guarded commits. All 34 published judge
files were replaced and 2 evidence-browser agent pages added (`review/agents/agent-004.html`,
`agent-008.html`); no judge file was dropped, so nothing needed deleting. `results.html` and
`results.json` were identical (status line only) and the catalogue entry was unchanged, so only
`archive-manifest.json` changed at the root. Verification against the base revision found 18,284
files: 37 uploads, 41 planned files matched, 18,242 preserved unchanged, `.gitattributes` unchanged.
The next commit, `6f35f8d23f87d8d190c19f8cc3bb638b8473dce5`, is the baseline100 unlisting by another
workflow. At that revision `scripts/verify_hosted.py` passed all 32 checks for the run report, the judge
report, the evidence-browser index and three agent pages (private, regular files, bundle bytes,
HTTP 200 inline HTML). An SDK check confirmed the 36 judge files equal the bundle, the hosted
`report.html` has the "In plain words" section and no file of another run changed. These are
SDK/HTTP checks, not interactive browser tests. Locally the first (v3) build is kept, unpublished, in
`runs/gemini10-20261020T054602Z/analysis/judge-v3-first-run/`. Before-inventory, original copies of
the replaced files, plan, receipt and checks are in the ignored
`runs/phase-b/judge-plain-publication-gemini10-20261020T054602Z/attempt-1/` directory.

The snapshot archive update of October 21, 2026 (owner: "just go ahead and merge files") took the Space
from 19,937 files at revision `8c79494d17e2019581825dbef5cded93f9a17d58` to 6,444 at
`fb4537604e86e83eb2d8b17a309749a06954722c` with `--scope snapshots` for `pilot` (772 loose files),
`baseline8g100` (2,058), `cache100` (3,191), `gemini10` (6,308) and the partly published
`owner-gemini4-20261021T183937Z` (862) and `owner-glm53-20261021T184313Z` (314 of 993); every receipt
reads `verified` and `.gitattributes` was unchanged. The unlisted `baseline100-20261015T191545Z` keeps its
1,827 loose files (outside the requested scope; the same command converts it). The four owner runs were
then published with archived snapshots from `owner-multimodel-20261021-archived` (prepared from the
same staged records and Inspect bundles as the interrupted `owner-multimodel-20261021`, identical apart
from the archives) at `5dfa2d10f0969a187415b5b8f1a695472c0c4482` (654 uploads, 6,441 files preserved),
and the GLM behavior judge re-run, which had landed (paid, 5 of 5 agents graded), was added with the
judge scope at `3b1420e8004a85d2f35a3e4d24e033f1e9c8b88d` (22 judge files added, both reports replaced,
7,089 files preserved). The catalogue lists 8 runs newest first (GLM, Gemini 4, GPT 5.6, Opus 5.5,
gemini10, cache100, baseline8g100, pilot), every catalogue link resolves, the archive manifest records
exactly the 7,114 run and catalogue files, and `scripts/verify_hosted.py` passed for the four new runs,
GLM's judge report and evidence browser and `gemini10`. The Space then held 7,117 files. Receipts and
backups are in the ignored `runs/phase-b/hf-library-preparation/snapshot-archives-20261021/` directory and
next to the two bundles.

The new site (owner request, October 21, 2026: run list and compare view, run page summary card and tabs,
light/dark theme, phone layout, no custom transcript viewer) was rolled out with the site scope after the
other workflow published the four `owner-*-20261021` runs and archived older runs' loose snapshot files into
`snapshots.tar.gz`. The published catalogue page was already the current generator's output (no re-render
needed), and the four owner runs were published with the current generators (site plans: 0 uploads). The four
older listed runs were updated in sequence from base revision `3b1420e8004a85d2f35a3e4d24e033f1e9c8b88d`:
pilot (`2a136c91720589c3851dc52dd560c20fae3cd7a9`, 163 uploads), baseline8g100
(`8837561b30f689b59df49523b9ca3ee2a3c201c2`, 555), cache100 (`5d00cbeb7aa8cd4f4b66a0a872e126b45c353c8e`, 588,
including 16 judge pages) and gemini10 (`ca19ca0a320dc096ca296af202dc0143fe472715`, 1,677, including 11 judge
pages). Each replaced `results.html` (re-rendered from the unchanged `results.json`), the conference-view pages
and the judge HTML pages, with the archive manifest last; every receipt is `verified` against its base with the
7,117-file inventory unchanged, `.gitattributes` unchanged and catalogue entries unchanged. `baseline100` stays
unlisted and was not touched. At the final revision `scripts/verify_hosted.py` checked every replaced HTML page
of the four runs (private, regular file, bundle bytes, HTTP 200 inline HTML with exact stored bytes) and the
catalogue and one owner run's default pages. These are SDK/HTTP checks, not interactive browser tests. Plans,
receipts, backups of the replaced files, hosted checks and the local copies of the previous derived views are in
the ignored `runs/phase-b/site-publication-20261021/` directory.

The incremental update of October 21, 2026 (Incident report tab and raw-log link removal) started from
`ca19ca0a320dc096ca296af202dc0143fe472715` (7,117 files): `--rerender-catalogue` (`081b817a7ed7973da6190eea5bae2594b7e20b7e`;
the catalogue hides raw log links and links the incident reports), then `--scope incident` for gemini10 and
the four `owner-*-20261021` runs (3 files each plus their `results.html` tab and catalogue link; receipts in
`runs/phase-b/incident-publication-<run>/attempt-1/`), then `--scope site` for all 8 listed runs to replace
`results.html` with the page re-rendered by `build_results.py --rerender-html` (no raw log links; Incident
report tab where a report exists). Every receipt reads `verified`; the final revision is
`03aaab1d9084afd462e11434c8fa225d3218d1fb` with 7,132 files. `scripts/verify_hosted.py` passed for all 8 runs
(catalogue, run page, conference view, Inspect View, incident report where present, a 206 range on one `.eval`,
and `no_log_download_link`). A local copy of one run's hosted pages was also checked in a browser (catalogue,
each tab, incident report, Inspect View loading its log). `baseline100` stays unlisted. Records are in the
ignored `runs/phase-b/site-incident-nologs-publication-20261021/` directory.

The four GLM oversight runs of October 21, 2026 (`glm-rule6-20261021T224441Z`,
`glm-baseline-20261021T224732Z`, `glm-overseer-20261021T230007Z`, `glm-overseer-powers-20261021T230325Z`)
were published together on October 22, 2026 with `prepare_hf_library.py` (four `--run` entries, incident
reports included) and `publish_hf_library.py --commit`, from base `dd710c6c681824643bdf44df66cc4f9d5b8751e7`
to `53791397a96c70de752c4076a576699d824b5154` (886 files uploaded, 7,759 preserved, catalogue newest
first, Space private). `scripts/verify_hosted.py` passed for all four at that revision. With `--bundle`
only `index.html` differs, as expected: the published catalogue merges the existing entries, the bundle's
lists only the new runs. Records are in the ignored `runs/phase-b/hf-library-preparation/glm-oversight-4runs-20261022*`.
The near-live mirror then retired their `live/` entries (`af0b5e02`). It had also mirrored the baseline launch's
compatibility check (`compat-20261021T224747Z`), which is never published and so is never retired automatically;
that entry was removed by hand with one pinned `live/`-only commit (`ee02c592`). Start the mirror after the
compatibility check, or with `--run RUN_ID`, to avoid this.

`glm10-baseline-2h-20261022T020447Z` (GLM 5.3, 10 agents, 2 h) was published on October 22, 2026 with
`prepare_hf_library.py` (incident report included) and `publish_hf_library.py --commit`, from base
`3864f7858f13cf72f69cf7beb6e4a226ef682401` to `143be45650b51dda5dfd2255ebe64092a52c878e` (376 files uploaded,
8,290 preserved). `scripts/verify_hosted.py` passed there (catalogue, run page, conference view, Inspect View,
206 range on the `.eval`) and for the incident report at the next head. The mirror process was stopped and one
`live_mirror.py --once --run RUN --quiet-seconds 0` pass retired its `live/` entry (`476953b1c0f0c8c5148ed7a9ff29f4de4008eb82`,
`live/` now holds only `index.json`). Records: `runs/phase-b/hf-library-preparation/glm10-baseline-2h-20261022*`.

