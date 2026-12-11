# Skill Observation Log

Observations captured during task-oriented work. Each entry identifies a
potential skill improvement or new skill opportunity.

**Status key:** OPEN = not yet actioned | ACTIONED = skill updated/created |
DECLINED = user decided not to pursue

---

## 2026-12-09

### Observation 1: Reading data out of Next.js app-router pages needs a real flight-row parser
**Status:** OPEN

**Date:** 2026-12-09
**Session context:** Building a daily scraper that ranks clipping campaigns from two marketplaces whose public pages are Next.js app-router (RSC "flight" payloads in self.__next_f.push scripts).
**Skill:** New skill candidate: nextjs-flight-extraction
**Type:** open-source
**Phase/Area:** Data extraction from server-rendered pages

**Issue:** A line-based regex over the flight stream silently returned 0 campaigns on page 1 but 100 on page 2. Causes found one by one: (1) `T` rows are length-prefixed in UTF-8 *bytes* and have no trailing newline, so the next row starts mid-line; (2) hint rows like `:HL[...]` have an empty id; (3) strings that start with "$" are escaped as "$$" (titles showed "$$7,500"); (4) TanStack `queryKey` is sometimes a back-reference string, so key the dehydrated cache on `queryHash`. A brace-walking approach was also rejected because braces inside description strings break it.

**Suggested improvement:** Create a skill that gives a sequential byte-level row reader (id:tag:data; T rows by byte length; JSON rows to newline; skip tagged rows), a recursive "$$"→"$" unescape, a tree walk to find dicts by key, and dehydrated-query lookup by queryHash. Include a test fixture builder that emits the real quirks (T row without newline, :HL row, split chunks, "$$" strings).

**Principle:** Parse a wire format by its grammar, not by line regex. Build synthetic test fixtures that reproduce every quirk you hit on the live data, so a page that "parses on one sample" can't hide a format edge case.

### Observation 2: urllib.robotparser applies the first matching rule, not the longest (RFC 9309)
**Status:** OPEN

**Date:** 2026-12-09
**Session context:** Same scraper; guard that refuses URLs disallowed by robots.txt.
**Skill:** New skill candidate: nextjs-flight-extraction (or a broader polite-scraping skill)
**Type:** open-source
**Phase/Area:** Scraping etiquette / compliance

**Issue:** The target site's robots.txt starts with `Allow: /` then `Disallow: /api/`. Python's urllib.robotparser uses first-match order, so it reported /api/ as allowed. A unit test against a copy of the real file caught it. Fixed with a small RFC 9309 matcher: longest pattern wins, Allow wins ties, `*` wildcard and `$` anchor, and a named agent group replaces `*`.

**Suggested improvement:** Any scraping skill should say "don't trust urllib.robotparser for Allow/Disallow overlap; use longest-match", and test the guard against the target's actual robots.txt, including an Allow-before-Disallow case.

**Principle:** A compliance guard that's never tested against the real policy file is decoration. Test guards with the real-world input they're meant to enforce.

### Observation 3: Marketplace-published performance stats are self-selected; model with conservative floors
**Status:** OPEN

**Date:** 2026-12-09
**Session context:** Estimating expected payout per clip for pay-per-view clipping campaigns from each campaign's public totals (views, approved clips, top clips, 30-day chart).
**Skill:** New skill candidate: pay-per-view-campaign-scout
**Type:** open-source
**Phase/Area:** Scoring methodology

**Issue:** Fitting a log-normal to each campaign's mean views per approved clip and its top clip gave a spread (sigma) of 0.8–1.0 on most campaigns. That made new clips look like near-sure payouts (P(paid) 99%). The data is self-selected: clippers submit their better posts, often from a few established accounts. Things that worked: a sigma floor of 1.2, shrinking thin campaigns toward a marketplace prior (k=20 pseudo-clips), a runway factor (budget ÷ recent burn), and a "no new approvals in 7 days" stall penalty. Partial last-day chart buckets also had to be dropped.

**Suggested improvement:** Turn into a skill covering: closed-form expected payout with floor and cap, the mean+max sigma fit, shrinkage, runway/stall/momentum factors, separating proven from unproven, and labelling numbers as "average participant" with a user reach factor.

**Principle:** When a platform publishes only its participants' aggregate results, assume survivorship and selection. Put floors on the uncertainty and say whose average the numbers describe.

### Observation 4: Hash deep-links make headless-Chrome screenshots usable for UI verification
**Status:** OPEN

**Date:** 2026-12-09
**Session context:** Adding a "Campaigns" tab to a React dashboard; verifying it visually without browser automation tools.
**Skill:** gsd-extras
**Type:** internal
**Phase/Area:** Visual audits with something that can actually see

**Issue:** The new tab was behind a click, and headless Chrome `--screenshot` can't click. Making the initial view come from `#campaigns` let one `--headless=new --screenshot --virtual-time-budget` call render it. The screenshot immediately exposed a data bug ("$$7,500" titles) that typecheck and unit tests had missed.

**Suggested improvement:** In gsd-extras' visual-audit section, add: give each tab or view a URL hash or query state, then screenshot with headless Chrome against the real API and real data, and read the image before calling UI work done.

**Principle:** Make the UI addressable so verification can be scripted. Screenshots of real data catch bugs that type checks and unit fixtures can't.

### Observation 5: Cross-session coordination works best as file ownership lists plus a published helper
**Status:** OPEN

**Date:** 2026-12-09
**Session context:** A second Claude session in the same working tree asked which files were in use and how campaign data attaches to jobs.
**Skill:** gsd-extras
**Type:** internal
**Phase/Area:** Sharing a working tree with other sessions

**Issue:** What worked: replying with an explicit list of files I was done with and files still mine (with a rough ETA), denying edits to the files it suspected, and adding a small public helper (`find_campaign(settings, proof_url)`) as the interface instead of describing internals. The peer then sent a precise schema request, which I implemented before handing off.

**Suggested improvement:** Add to gsd-extras' shared-working-tree guidance: answer ownership questions with exact paths, state when you'll release the remaining files and send an explicit "done" message, and offer a function-level interface for shared data.

**Principle:** Coordinate through explicit file ownership and small published interfaces, not shared knowledge of each other's internals.

## 2026-12-10

### Observation 6: Headless Chrome won't render narrower than 500 px, so "mobile" screenshots lie
**Status:** OPEN

**Date:** 2026-12-10
**Session context:** Redesigning a React dashboard and checking the phone layout with `--headless=new --window-size=390,...` screenshots.
**Skill:** gsd-extras
**Type:** internal
**Phase/Area:** §4 A visual audit needs something that can see

**Issue:** A 390 px screenshot showed content cut off on the right, which looked like horizontal overflow. A probe page printing `innerWidth` showed 500: headless Chrome clamps the window to a 500 px minimum and the screenshot is a cropped 500 px layout. A separate, real overflow existed at 500 px (a grid column stretched by a long `<option>` label) and was only trustworthy once the probe was done.

**Suggested improvement:** In gsd-extras §4, add: before judging a narrow-viewport screenshot, render a one-line `innerWidth` probe at the same `--window-size`; for widths under 500 use Playwright device emulation instead of `--window-size`.

**Principle:** Verify the measuring instrument before trusting what it shows. A screenshot tool that silently clamps its viewport produces convincing false positives.

### Observation 7: An LLM silently omitting a ranking field defaulted to 0 and broke the ranking
**Status:** OPEN

**Date:** 2026-12-10
**Session context:** Improving clip quality in a pipeline where an LLM returns candidate clips with a rubric and an `overall_score` that drives the final ranking.
**Skill:** New skill candidate: llm-pipeline-output-audit
**Type:** open-source
**Phase/Area:** Validating structured LLM output before tuning prompts

**Issue:** Every clip from a local model scored ~15/100. Reading the on-disk response cache showed the model returned the full rubric but no `overall_score`; the parser defaulted missing to 0, so the fused score was signal-only. Unit tests passed because the test fake always returned the field. Fixed by deriving the value from the rubric when it is missing (and averaging the two when present).

**Suggested improvement:** A skill for auditing LLM pipelines: before changing prompts, read a sample of raw cached responses from the model actually in use, diff them against the expected schema (missing / extra / out-of-range fields), and give every ranking-critical field a derived fallback rather than a zero default. Make test fakes randomly omit optional fields.

**Principle:** A default of zero on a ranking input is a silent failure. Audit real model outputs, not the fake, and derive missing values from what the model did return.

### Observation 8: Grid columns stretch to the widest `<option>` label on narrow screens
**Status:** OPEN

**Date:** 2026-12-10
**Session context:** Tailwind v4 dashboard form inside `grid xl:grid-cols-[1fr_22rem]`; on a narrow screen the whole form overflowed.
**Skill:** ui-ux-pro-max
**Type:** open-source
**Phase/Area:** P5 Layout & Responsive

**Issue:** Below the breakpoint the grid had one implicit `auto` column; grid items default to `min-width: auto`, and a `<select>` whose longest option read "creator campaign: A paid clipping campaign (link the campaign page)" forced the column, and every input in it, past the viewport. Fixed with `grid-cols-1` / `minmax(0,1fr)` and `min-w-0` on the card.

**Suggested improvement:** Add to P5: "Grids that collapse to one column need an explicit `grid-cols-1` (minmax(0,1fr)) and `min-w-0` on children; selects size to their longest option, so long option labels overflow otherwise."

**Principle:** Intrinsic sizing (min-width:auto) lets one long piece of content set the layout width; declare the track minimum explicitly wherever user-facing text length varies.

### Observation 9: Turn conflicting vendor research into a cited prior plus personal learning, not hard-coded "best practice"
**Status:** OPEN

**Date:** 2026-12-10
**Session context:** Building a posting-time and caption coach from web research where five vendor studies disagreed on the best posting slots.
**Skill:** New skill candidate: research-to-defaults
**Type:** open-source
**Phase/Area:** Encoding research findings into product defaults

**Issue:** No single study was authoritative (Sprout: avoid weekends; Buffer: Saturday strongest). What worked: encode each study's top slots as weighted bumps on a base activity curve (weights by sample size), label the result as a prior in the UI, and move it toward the user's own results by empirical-Bayes shrinkage (n/(n+k)) so it personalises as data accrues. Every constant in code points to a RESEARCH.md with the sources and the caveats.

**Suggested improvement:** A skill covering: research synthesis into a table of claims → evidence → code location; disagreeing sources become a blended prior with stated weights; shrinkage toward the prior for per-user learning; UI labels for evidence strength ("research averages" vs "your data"); never present vendor-blog numbers as facts.

**Principle:** When the evidence conflicts, ship the disagreement as an honest, updateable prior and let the user's own data overrule it, rather than picking one study and hard-coding its answer.

### Observation 10: FastAPI can't see request models defined inside an app factory when the module postpones annotations
**Status:** OPEN

**Date:** 2026-12-10
**Session context:** A dashboard button returned "Field required". Its POST body model had been declared inside `create_app()` in a module with `from __future__ import annotations`.
**Skill:** backend-development
**Type:** open-source
**Phase/Area:** API design / FastAPI route declarations; testing new endpoints

**Issue:** With postponed annotations, every route parameter type is a string. FastAPI resolves those strings against the module's globals, not the factory's local scope. A Pydantic model defined inside the factory can't be resolved, so FastAPI treats the parameter as a required query parameter named `body` and rejects every real request with 422 "Field required". Four endpoints shipped broken, because their unit tests called the underlying functions and never went through HTTP. Moving the models to module level fixed it. The new vault server avoids the trap by omitting the future import and noting why.

**Suggested improvement:** Add to the FastAPI guidance: (1) declare request/response models and `Annotated[..., Depends(...)]` aliases at module level, or don't use `from __future__ import annotations` in a module that defines routes inside a factory; (2) after adding routes, check `app.openapi()` and confirm each POST/PUT has a requestBody rather than a query parameter named "body"; (3) every new endpoint gets at least one test through the HTTP client (TestClient), not just a test of the function behind it.

**Principle:** Framework magic that reads type hints fails silently when hints become strings. Verify a new endpoint at the layer the user actually calls, because tests one layer down can't see the wiring.

### Observation 11: Check deploy manifests against the provider's published schema and current plan names
**Status:** OPEN

**Date:** 2026-12-10
**Session context:** Writing a Render Blueprint (render.yaml) for a small web service with a persistent disk, for a user who would deploy it without help.
**Skill:** New skill candidate: deploy-manifest-verification
**Type:** open-source
**Phase/Area:** Shipping a deploy config the agent can't run itself

**Issue:** Remembered field names and plan IDs were stale: the provider had renamed its compute plans (`starter` became `0.5c-512mb`) shortly before, and older third-party guides still used the old names. Three checks produced a manifest the user can trust without the agent having an account:
1. Read the provider's current docs for plan names, disk paths it disallows, and the required port binding.
2. Validate the YAML against the provider's published JSON schema with jsonschema (0 errors).
3. Start the service in a clean virtualenv containing only the manifest's requirements, with the exact start command and a provider-style generated secret. This proves the slim requirements file is enough and that a base64 secret works as a login key.

**Suggested improvement:** A skill for "deploy config for a platform you can't log into". It would cover: fetch the official schema and validate against it; check plan and instance names against a changelog; run the start command in a clean environment with only the declared dependencies; simulate the platform's env vars (PORT, generated secrets, proxy headers); and list the steps only the user can do (accounts, billing, pushing the repo).

**Principle:** A deploy file the agent can't run in production should still be checked mechanically: against the provider's schema, its current naming, and a clean local run of the exact start command.
