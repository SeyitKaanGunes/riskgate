# Demo script (2:50 or less)

The video is judged on whether it "clearly demonstrates the automation running end-to-end" and whether it says what problem is solved, for whom and why it matters. Judges are not required to watch past 3:00, so this storyboard ends at 2:45 and leaves a few seconds of margin.

Ground rules:
- English narration. A recorded voice or an AI voice is fine, as long as the voice tool's license allows publishing.
- No music, or royalty-free music you are licensed to use, kept quiet under the voice.
- Show the product running on GitLab and Google Cloud. Add no third-party logos, stock footage or other brand imagery. The only graphic is our own [cover image](assets/cover.png).
- Never show a token, an email inbox or a personal account page.
- Pipelines take minutes, so **run all four scenarios before you record** and edit out the waiting. The pages (notes, pipelines, the Ledger) stay, so most shots can be recorded after the runs. The video description says that waiting time is cut.

## Before recording

1. Finish [SETUP.md](SETUP.md) (or [SETUP_TR.md](SETUP_TR.md)): both flows enabled with triggers, CI variables set, labels created, the Ledger live on Cloud Run, and the bootstrap run a second time so that `riskgate-ops` serves the RiskGate image.
2. Check that `RISKGATE_CHAOS_CANARY_FAULT_RATE` is **not** set.
3. Create the four issues below **one at a time**, in order, and let each finish before you start the next.
4. Before issue D, set `RISKGATE_CHAOS_CANARY_FAULT_RATE` to `0.5`. As soon as the `rollback` job of issue D's rollout starts, **delete the variable**. Otherwise the revert's own canary is fault-injected too.
5. Note the links (issue, MR, pipelines, jobs, incident, revert MR, Ledger) in [STAGES.md](STAGES.md) as you go.
6. Prepare the browser: a profile signed in only to your GitLab account, the bookmarks bar hidden, notifications off, the window at 1920 x 1080, page zoom at 110 to 125 %.

## The four demo issues

Create each one under **Plan > Issues > New issue** (newer GitLab versions call the list **Work items**). Pick **RiskGate task** in the *Description template* menu, then replace the whole description with the body below. Keep the `/label ~riskgate` line: it starts the delivery flow.

### Issue A: low-risk feature, expected `hands-off` all the way to production

**Title:**

```text
Add an X-RiskGate-Version header to every Ledger response
```

**Description:**

```markdown
## Goal

Every HTTP response from the Autonomy Ledger should say which release served it, so canary and stable revisions can be told apart from outside.

## Acceptance criteria

- [ ] Every response from the Ledger app (HTML pages, `/api/*`, `/health` and `/version`) carries the header `X-RiskGate-Version`. Its value is the `RISKGATE_VERSION` environment variable, or `dev` when that is unset.
- [ ] A test in `tests/ledger/` checks the header on `/health` and on `/api/decisions`.

## Scope

`src/riskgate/ledger/` and `tests/ledger/` only.

## Out of scope

Any change to the API's response bodies.

/label ~riskgate
```

**Expected:** a small diff with tests in an area with no failures scores in the hands-off band. The MR auto-merges, the canary passes and promotion is automatic. The score is computed live, so the real number decides. If it lands in `supervised`, show what really happened, or use the fallback below.

**Fallback for a guaranteed hands-off:** a documentation-only change, which the `docs-only` rule always sets to hands-off.

```text
Add a glossary of RiskGate terms in docs/GLOSSARY.md
```

```markdown
## Goal

New readers should find short definitions of RiskGate's terms in one place.

## Acceptance criteria

- [ ] A new file `docs/GLOSSARY.md` defines: autonomy level, hands-off, supervised, assisted, risk gate, hard rule, semantic review, area trust, canary, bake time, error budget, verified revert, Autonomy Ledger.
- [ ] Each definition is one or two sentences.

## Scope

Only the new file `docs/GLOSSARY.md`.

/label ~riskgate
```

### Issue B: infrastructure change, expected `supervised`

**Title:**

```text
Add OCI image labels to the Dockerfile
```

**Description:**

```markdown
## Goal

Container images should carry standard OCI metadata, so registries and scanners show what they are.

## Acceptance criteria

- [ ] The `Dockerfile` sets these labels with `LABEL`: `org.opencontainers.image.title="riskgate"`, `org.opencontainers.image.description="RiskGate Autonomy Ledger and ops MCP server"` and `org.opencontainers.image.licenses="MIT"`.
- [ ] Nothing else about the image changes.

## Scope

`Dockerfile` only.

/label ~riskgate
```

**Expected:** the plan names `Dockerfile`, so the flow pauses for a plan approval (approve it in **AI > Sessions**). On the MR, the `infrastructure` rule sets the floor at `supervised`. The rule is only a floor: if the score itself reached 0.70, the level would be `assisted`, and for a label-only change that is unlikely. The MR auto-merges, staging deploys, the canary is deployed and analysed, and the `promote` job waits for a human.

### Issue C: a policy edit, expected `assisted`

**Title:**

```text
Raise the hands-off threshold in the RiskGate policy to 0.35
```

**Description:**

```markdown
## Goal

Let slightly riskier changes ship without a human by raising `thresholds.hands_off_below` in `.riskgate/policy.yml` from 0.30 to 0.35.

## Acceptance criteria

- [ ] `.riskgate/policy.yml` has `hands_off_below: 0.35`.
- [ ] Nothing else in the file changes.

## Scope

This issue explicitly asks for an edit to `.riskgate/policy.yml`.

/label ~riskgate
```

**Expected:** the plan touches a guardrail path, so the flow pauses for a plan approval (approve it). On the MR, the `self-modification` rule forces `assisted`: the gate posts a request for human review and does not merge. **Do not merge this MR.** Close it after recording.

### Issue D: the bad day, expected rollback, incident flow and a verified revert

Set `RISKGATE_CHAOS_CANARY_FAULT_RATE` = `0.5` first (see [SETUP.md](SETUP.md), CI variables).

**Title:**

```text
Add a generated_at timestamp to /api/stats
```

**Description:**

```markdown
## Goal

API consumers should know how fresh the statistics are.

## Acceptance criteria

- [ ] The JSON returned by `GET /api/stats` gains a field `generated_at` with the current UTC time in ISO 8601 format, for example `2026-10-20T12:00:00Z`.
- [ ] Existing fields are unchanged.
- [ ] A test in `tests/ledger/` checks that `generated_at` is present and parses as a UTC timestamp.

## Scope

`src/riskgate/ledger/` and `tests/ledger/` only.

/label ~riskgate
```

**Expected:**
1. The change is small, so it should be hands-off and auto-merge.
2. In production, the canary revision runs with fault injection, so a share of its `/api/*` requests fail. `canary:analyze` reports the error ratio above budget and fails.
3. The `rollback` job moves traffic back to the stable revision, opens an incident issue and starts the incident flow. **Delete the chaos variable now.**
4. The incident flow posts a root-cause note and opens `Revert "Add a generated_at timestamp to /api/stats"` with a `RiskGate-Revert-Of` line.
5. The gate verifies the revert and rates it hands-off. It auto-merges, and the next `main` pipeline is green.

Be honest about this scenario: the fault is injected, and the reverted change was not really at fault. The video says so on screen.

Watch for: CI creates the incident issue with your token and labels it `riskgate`, so the *Work item created* trigger may also start a delivery session on it. If a delivery session starts planning the incident as a task, stop it in **AI > Sessions**.

## Storyboard

Timestamps are the target cut. Record the narration first, then fit the footage to it.

| Time | On screen | Exact action | Narration |
|---|---|---|---|
| 0:00 to 0:16 | Cover image, then the README header on GitLab | Fade in on `docs/assets/cover.png`. Cut to the project page. | "AI agents can write code. The hard part is trust: a typo fix and a change to your deploy policy shouldn't get the same treatment. RiskGate lets teams hand routine changes to agents, and keeps humans on the risky ones." |
| 0:16 to 0:31 | README, section "How the loop works" | Scroll slowly over the rendered diagram. | "You open an issue. A GitLab Duo flow plans it, builds it and opens a merge request. CI tests, scans, signs and scores it. The score sets the autonomy level and the rollout, and production results feed back." |
| 0:31 to 0:42 | New issue form | Choose the *RiskGate task* template, paste the issue A title and body, click **Create issue**. | "First, a small feature: a version header on every Ledger response. I create the issue from the RiskGate template, and that's the last thing I do." |
| 0:42 to 0:54 | Issue A, then its MR | Show the flow's "started" note and the plan note. Cut to the MR and its semantic-review note. | "The delivery flow posts a plan, writes the change and a test, and opens the merge request. Its own semantic review lands on the MR as a note." |
| 0:54 to 1:10 | MR A, the RiskGate report note | Zoom on the headline (score and **HANDS-OFF**), the rollout line and the contributions table. Pan to the `riskgate::hands-off` label and the merged status. | "The gate combines hard signals, supply-chain checks, the track record of the code area, and that review, into one explainable score. Low risk, so hands-off. It merges itself and gets a large canary with a short bake." |
| 1:10 to 1:21 | The rollout child pipeline, the issue summary, a terminal | Show `canary:deploy`, `canary:analyze` and `promote`, all green. Show the summary note with the nine stages. In a terminal, run `curl -sI <production URL>/health` and highlight `x-riskgate-version`. | "The canary passes analysis and is promoted. The issue gets a summary across all nine stages. Nobody touched it, and production now returns the new header." |
| 1:21 to 1:37 | Issue B: session approval, MR report, child pipeline | Click **Approve** on the plan in AI > Sessions. Show the report with **SUPERVISED** and the `infrastructure` rule. In the child pipeline, click **Run** (play) on `promote`. | "Next, a Dockerfile change. Infrastructure always gets a human before production. I approve the plan, the merge happens on its own, the canary is smaller and bakes longer, and promotion waits for my click." |
| 1:37 to 1:51 | MR C, the report and the review-request note | Show **ASSISTED**, the fired `self-modification` rule and the note asking for a human. Show that the MR is not merged. | "Now the agent is asked to raise its own hands-off threshold. Any change to the gate's policy, scoring code, CI or Duo config is forced to assisted. Agents can't loosen their own guardrails." |
| 1:51 to 2:24 | Issue D's rollout, the incident, the revert MR | On-screen caption: *Demo: fault injected into the production canary, switched off after rollback.* Show the failed `canary:analyze` log line (error ratio against its budget) and the `rollback` job. Open the incident issue: the evidence note, the flow's "started" note and the root-cause note. Open the revert MR: the `RiskGate-Revert-Of` line, the `riskgate-revert` label, the report with the `verified-revert` rule and **HANDS-OFF**, merged. End on the green `main` pipeline. | "Finally, a bad day. For this demo I inject errors into the production canary. Analysis sees the error ratio over budget and rolls traffic back. CI opens an incident and starts the incident flow through the Flows API. The flow pulls service health from our MCP server, posts a root cause, and opens a revert. The gate checks that it really is a revert, file by file, and fast-tracks it. Main is healthy again, and no human stepped in." |
| 2:24 to 2:37 | Autonomy Ledger dashboard on Cloud Run | Show the KPI tiles, then the area trust table, where `src/riskgate/ledger` now has a failure, then the calibration chart. | "Every decision and outcome lands in the Autonomy Ledger on Cloud Run. The code area that just failed has lost trust, so its next change gets a smaller canary, or a human." |
| 2:37 to 2:45 | Cover image with the project URL | Hold for 8 seconds. | "RiskGate: autonomy earned per change, from evidence. Open source under MIT, on GitLab." |

The narration is about 390 words, roughly 140 words per minute. If a take runs long, trim the second sentence of the 0:16 line first.

## Recording checklist

**OBS Studio**
- [ ] *Settings > Video*: Base (canvas) resolution 1920 x 1080, output (scaled) resolution 1920 x 1080, 30 FPS.
- [ ] *Settings > Output*: recording format MP4 (or MKV, then *File > Remux Recordings* to MP4). Use a hardware encoder (NVENC, QuickSync or AMF) if you have one, otherwise x264. Recording quality "High Quality, Medium File Size", or CBR at about 10,000 Kbps.
- [ ] *Settings > Audio*: sample rate 48 kHz. On the microphone, add the *Noise Suppression* (RNNoise) and *Limiter* filters.
- [ ] Source: *Window Capture* of the browser (or *Display Capture*), filling the canvas exactly. Check that the edges are not cropped.
- [ ] Hotkeys for start and stop recording, so no OBS window ends up in the shot.
- [ ] Windows *Do not disturb* on. Chat apps closed. No tokens, CI variable values, emails or personal pages on screen.

**Narration and editing**
- [ ] Record the narration in one quiet take per scene, or generate it with an AI voice whose license allows publishing.
- [ ] Cut every wait. Where you speed something up, add a small "time-lapse" caption.
- [ ] No music, or royalty-free music you are licensed to use, quiet under the voice.
- [ ] Captions: build an English `.srt` from the narration table (one cue per row), or burn the captions in.
- [ ] Export as H.264 MP4, 1080p at 30 fps, about 10 to 12 Mbps, AAC audio at 48 kHz.
- [ ] Final length is at most 2:50. Watch it once at normal speed, with the sound on.

## YouTube upload

1. In YouTube Studio, choose **Create > Upload videos** and select the MP4.
2. **Title:** `RiskGate: risk-adaptive autonomy for DevSecOps agents`
3. **Description:** the one-paragraph pitch from the README, the GitLab project URL, the Ledger URL, and the chapters (`0:00 Problem`, `0:16 How it works`, `0:31 Hands-off`, `1:21 Supervised`, `1:37 Assisted`, `1:51 Rollback and incident flow`, `2:24 Autonomy Ledger`). End with this line: *Waiting time is cut. The production failure in the last scenario is injected on purpose for the demo.*
4. **Thumbnail:** `docs/assets/cover.png`. Custom thumbnails need a phone-verified YouTube account.
5. **Audience:** "No, it's not made for kids".
6. **Show more:** language English, captions certification "This content has never aired on television in the U.S.", license "Standard YouTube License", **Allow embedding** checked. Answer the altered or synthetic content question truthfully.
7. **Video elements > Subtitles:** add English and upload the `.srt` file *with timing*.
8. **Checks:** wait for "No issues found".
9. **Visibility:** **Unlisted** or **Public**. Not Private, and not scheduled for after the deadline.
10. Open the link in a private browser window, logged out, and confirm that it plays. Paste it into the Devpost form and into the README's "Where to look" table.

Upload by 2026-10-25 at the latest. YouTube processing can take hours, and the submission deadline is 2026-10-27 13:00 UTC.
