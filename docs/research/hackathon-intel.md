# Hackathon intel: GitLab Transcend "Life After Code"

Research date: 2026-10-09 (morning UTC). Researcher: subagent for the RiskGate build.
Scope: everything published about the hackathon beyond the bare rules, how judges will evaluate, what the
provisioned access really allows, known gotchas reported by other participants so far, the quickstart,
and prior-edition winners (judge-taste signals).

Legend: **VERIFIED** = read in a primary source today (URL given). **UNVERIFIED** = inferred, second-hand,
or one participant's report that GitLab has not confirmed.

---

## 0. TL;DR for the RiskGate team (read this first)

1. **Hard deadline: 2026-10-27 13:00 UTC (16:00 Istanbul).** Official Rules say 13:00 UTC; the contributors
   site code says 14:00 UTC. Rules prevail, so plan for 13:00 UTC. Judging is 2026-10-28 to 2026-11-14 (rules);
   winners around 2026-11-16 14:00 UTC.
2. **Build in the provisioned subgroup, not a personal namespace.** Duo Agent Platform features
   (`AI_WORKFLOWS`, `AI_CATALOG`) report `requiredPlan=premium` in a personal namespace and are only available
   in the entrant group. A GitLab judge (Dennis Meister) told a participant to move the project into the
   provisioned showcase project. Provisioned path: `gitlab-ai-hackathon/transcend-october-2026/<gitlab_user_id>/showcase` (public).
3. **Flows cannot merge MRs, approve, close, or create releases. This is in the GitLab source code
   (VERIFIED).** The `ai_workflows` token scope allows only GET/HEAD, MR create, and MR update on the MR API.
   On the Releases API it allows GET/HEAD only. The `/merge`, `/approve`, `/close` quick actions are blocked with
   `Quick actions merge cannot be used with AI workflows.` So RiskGate's "low risk → auto-merge" and
   "create a GitLab Release" steps **must run in CI jobs**, not inside the flow:
   - Release: CI job with `CI_JOB_TOKEN`. The job token can use every endpoint of the Releases API (VERIFIED).
   - Merge: `CI_JOB_TOKEN` can only GET MRs and cannot post MR notes (VERIFIED). Participants get no project
     access tokens or bot service accounts (GitLab said so). The only route left is the entrant's own PAT,
     stored as a masked CI variable. Its actions show up as you, not as a bot.
4. **Your role is the custom "Developer + AI" role, not Maintainer.** Per the GitLab team it includes
   "Manage CI/CD variables", "Manage AI catalog items" and "Configure AI catalog items". It does **not** include
   any of these:
   - Maintainer
   - project access tokens or service accounts
   - project webhooks
   - protected tags
   - protected environments or deployment approvals
   - changing project settings (visibility, description, approval settings)
   - **GitLab-managed OpenTofu/Terraform state**. GitLab said it "won't be able to grant access". Another
     participant moved state to a GCS bucket, and **RiskGate should do the same**.
5. **The default branch is now Developer-pushable and Developer-mergeable, with force-push disabled.** GitLab
   fixed this for every subgroup on 2026-10-06/07. Pages access was also switched to "Everyone" for all hackathon
   projects. You can ask in your onboarding issue for "Pipelines must succeed" to be turned on; GitLab enabled it
   for another participant.
6. **Credits are opaque.** One participant got "No credits remain for this billing period" in Duo Chat on
   2026-10-08 even though a flow had run that morning. The credits usage API returns no permission for entrants.
   No official answer yet, so budget flow runs and record the demo early.
7. **Anonymous visitors cannot open agent session pages.** `/-/automate/agent-sessions/<id>` returns 404
   when logged out (VERIFIED today). Flow-authored MR and issue notes *are* publicly readable. Put the evidence
   in notes, the README and the video.
8. **Flow runs show up as CI pipelines** with `source: duo_workflow`, `ref: refs/workloads/<id>`, and one job
   named `workload` tagged `gitlab--duo` (VERIFIED on a participant project). They therefore count toward the
   required "visible CI/CD pipeline history showing your automation running".
9. **Freeze after the deadline.** No changes to the repo, video or submission until winners are announced.
   Changes during judging "put your eligibility at risk". RiskGate's autonomous loops (scheduled pipelines,
   monitor agent opening MRs, ledger commits) **must be paused** at the deadline, while the deployed app
   **stays live** until about 2026-11-16.
10. **Prior art is crowded and the judges know it.**
    - Lee Tickett and Mattias Michaux judged the Feb 2026 edition. There, *Launch Control* won "Easiest to Use"
      with almost exactly RiskGate's gate idea: a 4-agent flow, an 11-signal weighted risk score, a policy-as-code
      `risk-matrix.yaml`, and GO / NEEDS_REVIEW / BLOCK.
    - In June 2026, *Stayed Shipped* (a "survival ledger" for AI-merged changes) took Tech Implementation runner-up.
    - Already in this edition, `earned-autonomy` (Brier-scored risk forecasts that unlock assisted → supervised →
      hands-off) and `gitdone` (issue → Cloud Run with rollback guard) are public and very close to RiskGate.
    - RiskGate's Innovation score depends on a sharp differentiator (see §9).

---

## 1. Official sources read

| Source | URL | Notes |
|---|---|---|
| Devpost overview | https://gitlab-transcend.devpost.com/ | Read via `r.jina.ai` (Devpost blocks direct fetch with Cloudflare). 1,368 registrants on 2026-10-09. |
| Devpost resources + FAQ | https://gitlab-transcend.devpost.com/resources | Full FAQ captured below |
| Devpost official rules | https://gitlab-transcend.devpost.com/rules | Binding source |
| Devpost updates | https://gitlab-transcend.devpost.com/updates | 2 updates as of 2026-10-09 |
| Devpost discussions | https://gitlab-transcend.devpost.com/forum_topics | "No topics have been created yet." (2026-10-09) |
| Devpost gallery | https://gitlab-transcend.devpost.com/project-gallery | Not published yet. Filters: Start Fresh / Bring Your Own x Assisted / Supervised / Hands-off; opt-in "Most Environmentally Impactful". |
| Contributor onboarding page | https://contributors.gitlab.com/transcend-hackathon | Public; registration form needs login |
| Contributor platform source (public) | https://gitlab.com/gitlab-org/developer-relations/contributor-success/contributors-gitlab-com | Provisioning code, onboarding issue template, dates |
| Participant template | https://gitlab.com/gitlab-ai-hackathon/project-templates/participant-template | `agents/agent.yml.template`, `flows/flow.yml.template` |
| Participant onboarding issues (public) | `https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/<id>/showcase/-/work_items/1` | GitLab team Q&A, i.e. the de facto known-issues list |
| GitLab blog (Transcend announcements, 2026-10-06) | https://about.gitlab.com/blog/transcend-india-announcements/ | Hackathon = "three-week hackathon in partnership with Anthropic and Google Cloud" |
| GitLab blog (June edition recap, 2026-07-20, by judge Mattias Michaux) | https://about.gitlab.com/blog/gitlab-transcend-hackathon-orbit/ | Judge-taste signals |
| Feb–Mar 2026 edition (GitLab AI Hackathon) | https://gitlab.devpost.com/ (+ /updates, /resources) | Same judges partly; winners analysed in §8 |
| June 2026 edition | https://gitlab-transcend-june-2026.devpost.com/ | Orbit-themed; winners in §8 |
| Quickstart doc | https://docs.gitlab.com/user/get_started/get_started_agent_platform/ (source `doc/user/get_started/get_started_agent_platform.md`, last commit 2026-10-07) | §7 |
| CI job token doc | https://docs.gitlab.com/ci/jobs/ci_job_token/ (source `doc/ci/jobs/ci_job_token.md`) | §5 |
| GitLab source (AI workflow restrictions) | `lib/api/merge_requests.rb`, `lib/api/releases.rb`, `ee/app/services/ee/quick_actions/interpret_service.rb` on gitlab-org/gitlab master | §5 |
| Hackathon walkthrough video | https://www.youtube.com/watch?v=VNU-fs60FE0 | "Life after code: Transcend Hackathon Process Walkthrough", GitLab Unfiltered, 2:44, published 2026-10-02. Captions not retrievable. |

---

## 2. Dates and events

| What | When | Source |
|---|---|---|
| Registration | 2026-09-29 10:00 UTC → 2026-10-27 13:00 UTC | Rules §1 |
| Submission period | 2026-10-05 10:00 UTC → **2026-10-27 13:00 UTC** | Rules §1, Devpost header "Deadline: Oct 27, 2026 @ 1:00pm UTC" |
| Contributors-site deadline (conflicting) | `SUBMISSIONS_CLOSE = 2026-10-27T14:00:00Z` | `transcendDates.ts` in contributors repo. **Rules prevail (§11 of rules), so use 13:00 UTC.** |
| Judging | 2026-10-28 10:00 UTC → 2026-11-14 17:00 UTC (rules); contributors site says until 2026-11-11 17:00 UTC | Rules §1; `transcendDates.ts` |
| Winners announced | on or around 2026-11-16 14:00 UTC | Rules §1 |
| GitLab provisioning/approvals | started 2026-10-05; about 24 business hours per request | Contributors page; Devpost FAQ |
| **Build Session** (live walkthrough + Q&A) with judges Missy Davies and Dennis Meister | **Fri 2026-10-09, 14:00 UTC / 10:00 ET**; Zoom webinar, registration at https://us02web.zoom.us/webinar/register/6917903698559/WN_UAWUWuAjRWuU0dtfgoo0DA (also http://bit.ly/gitlablac26bsrp). "We record it." | Devpost update 46858; resources |
| Discord office hours #1 | Thu 2026-10-15, 19:00–20:00 UTC / 15:00–16:00 ET | Resources |
| Discord office hours #2 | Tue 2026-10-20, 10:00 UTC / 06:00–07:00 ET | Resources |
| GitLab Transcend sessions on demand | https://about.gitlab.com/events/transcend/virtual/ (recorded 2026-10-06). Relevant talks: "Agentic Workflows in Your Software Lifecycle", "Governing AI Agents: Compliance and Security", "Scaling AI Agent Workflows with GitLab Orbit" | Devpost update 46878 |
| Deployed project must stay live | until winners are announced (~2026-11-16) | FAQ; Rules |

Support channels:
- **#transcend-hackathon** in the GitLab Discord (https://discord.gg/gitlab) is for technical questions.
- The Devpost discussion board is for rules and platform questions.
- In any issue or MR, @-mention `gitlab-org/developer-relations/contributor-success` (from the onboarding issue
  template). The team answers in onboarding issues within about a day.

Eligibility note: excluded locations are Brazil, China, Quebec, Russia, Cuba, Iran, North Korea, Syria, and
the Crimea, Donetsk and Luhansk regions (Rules §3). **Turkey is not excluded.** There is no team-size limit.

---

## 3. Judging (VERIFIED from Rules §6 + overview)

**Stage One (pass/fail):** does the project "reasonably fit the theme and reasonably use GitLab Duo Agent
Platform"? The contributors page puts it as "does the project fit the theme and genuinely use GitLab AI features?"

**Stage Two: five equally weighted criteria.** These are quoted from the rules. The tie-break order is the order
listed (Tech Impl first):
1. **Technological Implementation:** "How thoroughly and skillfully does the project use GitLab to automate the post-code DevSecOps lifecycle? Does the code and pipeline config reflect genuine effort and a working, non-trivial implementation?"
2. **Design:** "Does the project deliver a complete, coherent end-to-end workflow, not just a technical proof of concept?"
3. **Potential Impact:** "Does the project make a credible, specific case for solving a real problem for a real audience — and does the solution actually address that problem based on what's demonstrated?"
4. **Innovation / Idea:** "How creative and novel is the concept and how inventively does it apply agentic automation compared to existing concepts?"
5. **Presentation:** "Does the video clearly demonstrate the automation running end-to-end? Does it communicate what problem is solved, who it's for, and why it matters? Is the overall presentation easy to follow?"

**Stage Three: Google Cloud bonus, up to +0.2.** The final score runs from 1 to 5.2. Requirements:
- The GCP deployment code is in the public repo.
- A public link to the live project on Google Cloud, available to judges.

The contributors page words this as "Projects deployed on Google Cloud score higher on technological implementation."

**Method caveats in the rules:**
- Judging "may utilize expert panels, peer review, **automated AI-driven analysis**, or any combination".
  Write the README and description so a machine can verify each claim: link every claim to a pipeline, MR or note.
- "Judges are not required to test the Project and may choose to judge based solely on the text description,
  images, and video." The video and README carry the score.

**Judges listed** (Devpost overview):

| Judge | Title | Company |
|---|---|---|
| Missy Davies | Fullstack Engineer | GitLab (GitLab handle `missy-gitlab`; runs the Build Session) |
| Mattias Michaux | Fullstack Engineer | GitLab (also judged Feb 2026; wrote the June recap blog) |
| Dennis Meister | Full Stack Engineer | GitLab (handle `dmeister93`; answers onboarding issues) |
| Lee Tickett | Principal Fullstack Engineer | GitLab (also judged Feb 2026) |
| Rajesh Agadi | Principal Architect | Google (also judged Feb 2026) |
| Luca Chun Lun Lit | Applied AI Engineer | company not listed (also Feb 2026) |
| Alan Zhang | Member of Technical Staff | company not listed |
| Jackson Dolphin | Customer Success | company not listed |

Devpost names "judges from GitLab, Google, and Anthropic". Which of the unlisted judges are from Anthropic is
**UNVERIFIED**.

**Prizes** (total $45,000; Rules §8). **Each project can win one Path prize plus one Special prize.**

| Prize | Amount | Notes |
|---|---|---|
| Path A Best Assisted / Supervised / **Hands-off** Agent | $4k / $4k / **$5k** | One each |
| Path B Best Assisted / Supervised / Hands-off Agent | $4k / $4k / $5k | One each |
| **Most Stages Covered** | **$5k x 2 (one per Path)** | "touch the most post-code DevSecOps lifecycle stages in the most creative way" (overview). The rules say "touch the most DevSecOps lifecycle steps … in the most creative way". |
| Most Environmentally Impactful | $5k x 1 | Opt-in on the form; quantify with SCI (Software Carbon Intensity) using "latest public measurement methodologies" |
| Most Creative | $4k x 1 | = the highest Innovation/Idea score |

RiskGate's natural stack is **Path A Best Hands-off ($5k) + Most Stages Covered ($5k)**.

**What counts as "touching" a stage (VERIFIED, overview):** "You do not have to use every feature inside a stage.
**Touching the stage counts.**" No finer definition has been published. The official stage links now redirect to
these docs pages, which are the best reference for "features in a stage":

| Stage | Official link redirects to | Features named there |
|---|---|---|
| plan | docs.gitlab.com/user/get_started/get_started_planning_work/ | milestones, iterations, epics, issues, tasks, OKRs, boards, labels, roadmaps, time tracking, requirements, wikis |
| create | …/get_started_managing_code/ | repo, Web IDE, workspaces, MRs, reviews, suggestions, MR approvals, Code Owners, merge methods, protected branches |
| verify | docs.gitlab.com/ci/ | CI/CD |
| package | docs.gitlab.com/user/packages/package_registry/ | package registry (+ container registry) |
| secure | docs.gitlab.com/user/application_security/get-started-security/ | SAST, secret detection, dependency scanning, DAST, etc. |
| release | …/get_started_deploy_release/ | packages/registries, environments, review apps, protected environments, deployment safety, deployment approvals, **Releases**, **incremental rollouts**, **feature flags**, Pages, Auto Deploy |
| configure | …/get_started_managing_infrastructure/ | **Infrastructure as Code (OpenTofu/Terraform)**, Kubernetes clusters/agent, runbooks |
| monitor | …/get_started_monitoring/ | error tracking, **incident management (alerts, incidents)**, insights dashboards, runbooks |
| govern | docs.gitlab.com/user/compliance/ | compliant workflow automation, audit management, policy management |

Stage one-liners from https://about.gitlab.com/topics/devops/:

| Stage | One-liner |
|---|---|
| Plan | "Organize the work that needs to be done, prioritize it, and track its completion." |
| Create | "Write, design, develop and securely manage code and project data with your team." |
| Verify | "Ensure that your code works correctly and adheres to your quality standards." |
| Package | "Package your applications and dependencies, manage containers, and build artifacts." |
| Secure | "Check for vulnerabilities through static and dynamic tests, fuzz testing, and dependency scanning." |
| Release | "Deploy the software to end users." |
| Configure | "Manage and configure the infrastructure required to support your applications." |
| Monitor | "Track performance metrics and errors to help reduce the severity and frequency of incidents." |
| Govern | "Manage security vulnerabilities, policies, and compliance across your organization." |

Practical advice:
- Make each of the 9 stages *visibly* touched by an agent or flow action, not just by a CI job.
- Give a stage-by-stage evidence table in the README, with links to a pipeline, MR or note for each stage.
  `gitdone` already does this, and judges will compare.

---

## 4. Submission requirements (VERIFIED; Rules §4 + overview "What to Submit")

1. The project, built with GitLab Duo Agent Platform features ("agents, flows, or MCP clients"; the overview
   also says "agents, flows, triggers, and MCP servers").
2. A text description: what it does, the problem it solves, how GitLab automates the post-code lifecycle.
3. A **public GitLab project URL** with all source, assets and run instructions.
   - The **MIT license** must be detectable and visible at the top of the repo page (About section). LICENSE goes
     in the repo root.
   - FAQ: "everything that you use or make must be MIT-licensed". The rules are softer: third-party components
     may use any OSI-approved license.
   - Original work, *including agent configuration YAML files*, is under MIT + the GitLab DCO 1.1.
   - **Visible CI/CD pipeline history showing the automation running.**
4. **Demo video**:
   - Under 3 minutes; judges are not required to watch past 3:00.
   - On YouTube, Public or Unlisted, not Private (FAQ). The rules say "publicly visible on YouTube".
   - Must show the project functioning on its intended platform.
   - No third-party trademarks or copyrighted music unless you have permission.
   - In English, or with an English translation.
5. Optional GCP bonus: a live Google Cloud link plus deployment code in the repo.
6. Optional Most Environmentally Impactful: opt-in plus an SCI-quantified explanation.
7. Path A: the project must be **newly created on or after 2026-10-05**. Deployment is optional for Path A.

**FAQ advice on AI use** (Devpost resources):
- Do use AI to scaffold, debug, iterate, and to **narrate the demo video** ("A clear narrated walkthrough beats a
  silent screen recording").
- Do understand and own what the AI creates.
- **Don't let AI name the project** ("AI-generated names all blur together… Pick a name that says what it does").
- **Don't describe the project in vague terms.**

**After the deadline:** the FAQ says "leave everything alone until winners are announced. That includes your
submission form, your code repository, your video, and anything linked from your submission." To keep working,
fork or copy the repo. If the live deployment goes down you are not disqualified, but "may score lower".

**Multiple submissions** are allowed if each is substantially different.

**Video tips from the previous GitLab/Devpost hackathon** (update 42191, Feb 2026, same administrator):
- Cover how the project meets the requirements, the tools used, the problem, and the solution.
- Show how real users interact with it.
- Script and rehearse.
- Upload early; YouTube processing can take hours.

---

## 5. What you actually get after onboarding (VERIFIED unless marked)

### 5.1 Onboarding flow

From https://contributors.gitlab.com/transcend-hackathon and the provisioning source:
1. Register on Devpost.
2. On the contributors site, click **Get started** on the Transcend card and submit your **Devpost username**
   (login required). One registration per GitLab user and per Devpost username.
3. An admin approves the request (about 24 business hours; approvals started 2026-10-05).
   `TranscendHackathon::ProvisioningService` then runs:

```ruby
NAMESPACE_ID = 142_538_134                     # gitlab-ai-hackathon/transcend-october-2026
MEMBER_ROLE_ID = 3_007_169                     # custom role "Developer + AI"
DEVELOPER_ACCESS_LEVEL = 30
PARTICIPANT_PROJECT_CREATION_LEVEL = 'developer'
PARTICIPANT_PAGES_ACCESS_LEVEL = 'enabled'
PARTICIPANT_BRANCH_PROTECTION = { allowed_to_push: [{ access_level: 30 }], allowed_to_merge: [{ access_level: 30 }], allow_force_push: false }
PARTICIPANT_PROJECT_NAME = 'Showcase'          # slug 'showcase'
ONBOARDING_ISSUE_TITLE = 'Welcome to the Transcend Hackathon 🎉'
```

and in the model:

```ruby
HACKATHON_ID = 'transcend-october-2026'
PROJECT_NAMESPACE_PATH = "gitlab-ai-hackathon/#{HACKATHON_ID}"
def group_path   = "#{PROJECT_NAMESPACE_PATH}/#{user_id}"      # subgroup = your numeric GitLab user id
def project_path = "#{group_path}/showcase"
def onboarding_issue_url = "https://gitlab.com/#{project_path}/-/work_items/1"
```

What gets created:
- **One public subgroup per participant**, `gitlab-ai-hackathon/transcend-october-2026/<numeric_user_id>`. The
  group is created with `visibility: 'public'` and `project_creation_level: 'developer'`.
- **One public project** `…/<user_id>/showcase`, initialised with a README, Pages enabled, and an onboarding
  issue (#1) assigned to you.
- You are added to the subgroup at **Developer (30) + custom member role 3007169 ("Developer + AI")**. You can
  create more projects in the subgroup.

Scale: on 2026-10-09 the parent group had **311 participant subgroups and 338 public projects** (API
`x-total`). The parent group description says: "One subgroup per participant is provisioned under here by
contributors.gitlab.com. Do NOT enable observability on this group, and do NOT add group-level secrets here."

### 5.2 Must the submission live in the provisioned space?

- The rules only require "a public GitLab URL". They do not mandate the provisioned project.
- **In practice yes.** On 2026-10-07 a participant reported that in their personal namespace "AI_WORKFLOWS and
  AI_CATALOG [are] unavailable there (requiredPlan=premium), while my entrant group reports both available".
- Dennis Meister (judge) replied: "We provisioned the project for you for exactly that reason! … so yes please,
  move your project to your showcase project."
- **Conclusion:** host RiskGate in `transcend-october-2026/<id>/` (the `showcase` project or a sibling project).
  A personal namespace is on the Free plan and has no Duo Agent Platform. Source:
  https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/42708737/showcase/-/work_items/1
- Visibility of new sibling projects: one participant could not make self-created projects public, getting a 403
  on project settings (`810097`). Yet 31 non-showcase sibling projects in the group are public. **UNVERIFIED**
  whether you can pick "Public" at creation time. The safe choice is the already-public `showcase` project.
  You cannot rename it, because project settings return 403 for Developer.

### 5.3 Tier, runners, models, credits

| Item | Finding | Status |
|---|---|---|
| Tier | The entrant group has Duo Agent Platform (`AI_WORKFLOWS`, `AI_CATALOG` available; personal namespace says `requiredPlan=premium`). Exact plan (Premium vs Ultimate) is not visible anonymously. Ultimate-only security features (dependency scanning, container scanning, DAST, vulnerability report, security policies) are **UNVERIFIED**. Secret detection jobs run fine in participant pipelines. | Partly verified |
| Runners | Parent group `shared_runners_setting: enabled` (API). Participant pipelines run on GitLab-hosted runners with empty tags. Flow sessions run as a CI job `workload` tagged `gitlab--duo`, pipeline `source: duo_workflow`, ref `refs/workloads/<hash>`. | VERIFIED |
| Compute-minute quota | Not published. A participant asked; no answer yet. | UNVERIFIED |
| Models | Participants cannot pick models: model selection needs the **Owner** role on the top-level group (`gitlab-ai-hackathon`), set under Settings > GitLab Duo > Model selection. The docs default for "all other agents" (custom agents/flows) on GitLab.com is a Claude Sonnet model (docs list "Claude Sonnet 5.5"). In the Feb 2026 sandbox, GitLab said "Agents run within GitLab have access to the Anthropic Models by default. You can't change this in this sandbox." | Docs read; exact model in this sandbox UNVERIFIED |
| Duo credits | No published allocation. Credits API gives entrants no permission. **One participant saw "No credits remain for this billing period" in Duo Chat (2026-10-08)**; still unanswered. Credit spend caps exist at subscription/group/user level (Transcend announcement, 2026-10-06). | UNVERIFIED / risk |
| Observability | Optional per-subgroup GitLab Observability instance: subgroup → **Observe → Observability configuration → Enable Observability**. Takes up to 10 minutes and gives an OpenTelemetry endpoint for traces, metrics and logs. "Not required to submit or to win." | VERIFIED (onboarding issue template + contributors page) |
| GitLab Orbit (knowledge graph) | Beta on GitLab.com, "GA next month" (announcement 2026-10-06). Used by the June edition. Tools `query_graph`, `get_graph_schema` (seen in Stayed Shipped). Availability in this group is **UNVERIFIED**. | UNVERIFIED |
| Google Cloud | Not provided. Bring your own project; new customers get $300 free credit (https://cloud.google.com/free). | VERIFIED |

### 5.4 The "Developer + AI" role: what works and what does not

Sources:
- GitLab team replies in onboarding issues `43101620`, `7239454`, `41828448`, `43068850`, `41075490`, `42708737`
  (all under https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/…/showcase/-/work_items/1)
- Participant reports in `2870391`, `810097`, `10824950`, `35646169`, `43117297`, `33265608`

| Capability | Status | Evidence |
|---|---|---|
| Push/merge to default branch (Developer) | **Works** (fixed 2026-10-06/07 for all subgroups and new projects). Force push disabled. | Dennis Meister in 41828448, 41075490 |
| CI/CD variables | **Works** ("Developer + AI role includes Manage CI/CD variables"). One participant reported a 403 on settings (810097), unresolved. | Missy/Dennis in 7239454, 43101620 |
| Create/configure AI Catalog agents and flows | **Should work** ("Manage AI catalog items", "Configure AI catalog items"). Several participants run custom flows. | Missy/Dennis |
| Adding flow triggers | **Mixed.** One participant says they cannot add triggers ("Merge request created", "Pipeline failed"), unanswered (43117297). Others have mention, assign-reviewer and work-item-created triggers running. | 43117297 vs gitdone/earned-autonomy |
| Starting flows via REST API (`POST /api/v4/ai/duo_workflows/workflows`) | **Works with a user PAT.** **`CI_JOB_TOKEN` gets 401.** | zacwhite (7239454), romamo (2870391) |
| Project access tokens / bot service accounts | **Not available.** GitLab: "we won't be creating project access tokens or service accounts for individual projects during the hackathon". Suggested alternative: run as a custom flow, whose own service account shows as a bot author. | Missy in 43068850 |
| Maintainer role | **Refused** ("We prefer not to give Maintainer"). | Dennis in 43101620 |
| Project webhooks | Not available (glab uses the same permissions). One participant switched to polling the API every minute. | 7239454 |
| **GitLab-managed OpenTofu/Terraform state** | **Not available.** "we won't be able to grant access to GitLab-managed OpenTofu state". The workaround in use is a **GCS bucket backend**. | Missy + zacwhite in 7239454 |
| Protected tags | Developer + AI cannot manage them (asked for `v*`, pending). Protected CI variables are therefore not exposed to tag pipelines. Deploy from `main` (protected) instead, or don't mark the variables protected. | 10824950, 35646169 |
| Project settings (visibility, description, topics, MR approval settings) | 403 for Developer; ask the team. "Pipelines must succeed" was enabled on request. | 810097, 35646169, 41828448 |
| Pages | Default was "Only project members"; **changed to Everyone for all hackathon projects on 2026-10-07**. | Dennis in 43101620 |
| Approving MRs authored by a flow | **Open issue.** `user_can_approve: false` on MRs opened by the flow service account; UI shows "Approval is optional", no Approve button (43101620, 2026-10-09). Another participant asked to allow author self-approval (35646169). A "Merge request approved" trigger is therefore unreliable as a human gate. Workaround used: a **Mention** trigger, where approval = a human mentions the flow's service account. | 43101620, earned-autonomy README |
| AgentComponent human-approval fields | One report: the New-flow form **rejected `require_tool_approval` and `on_tool_approval_request`** on AgentComponent (33265608, 2026-10-06). Asked whether `HumanInputComponent` is the supported way; unanswered. | UNVERIFIED |
| Deleting projects | Developer cannot; ask the team (they deleted one on request). | 43068850 |
| Adding teammates | Asked, unanswered (34656727). Presumably each teammate onboards separately. | UNVERIFIED |

### 5.5 Hard platform limits for flows (VERIFIED in GitLab source, master, 2026-10-09)

`lib/api/merge_requests.rb`:

```ruby
allow_access_with_scope :ai_workflows, if: ->(request) do
  request.get? || request.head? || mr_update?(request) || mr_create?(request)
end
```

There is no accept/merge endpoint in this list, so the flow's `GITLAB_TOKEN` (scope `ai_workflows`) cannot merge.

`lib/api/releases.rb`:

```ruby
allow_access_with_scope :ai_workflows, if: ->(request) { request.get? || request.head? }
```

Flows cannot create releases.

`ee/app/services/ee/quick_actions/interpret_service.rb`:

```ruby
# Actions that dangerously change state or trigger side effects (e.g. /merge, /close,
# /approve) are intentionally excluded and remain blocked.
ALLOWED_AI_QUICK_ACTIONS = %i[
  label unlabel relabel milestone remove_milestone assign unassign reassign
  request_review unassign_reviewer reassign_reviewer title due remove_due_date
  estimate remove_estimate spend remove_time_spent weight clear_weight
  health_status clear_health_status iteration remove_iteration status draft ready
].freeze
...
message = "Quick actions #{blocked.join(', ')} cannot be used with AI workflows."
```

A participant (`gitdone`, docs/capability-test.md, 2026-10-09) hit this live: "GitLab then blocked the merge
(`Quick actions merge cannot be used with AI workflows`, merge API 403) and the flow token cannot create
releases." They re-categorised their entry as **Supervised**, with one human Merge click.

**`CI_JOB_TOKEN` scope** (https://docs.gitlab.com/ci/jobs/ci_job_token/, VERIFIED):

| API | `CI_JOB_TOKEN` access |
|---|---|
| Releases, Release links | **all endpoints** |
| Deployments, Environments | **all endpoints** |
| Packages | all endpoints (also container and package registry auth) |
| Merge requests | **GET only** (`GET /projects/:id/merge_requests[/:iid]`) |
| Notes | **GET MR notes only**; it cannot post comments |
| Pipelines | only `PUT …/pipelines/:id/metadata` |
| Pipeline triggers | only `POST /projects/:id/trigger/pipeline` |
| Tags | GET only |
| Feature Flags API | not listed |

**Implications for RiskGate's hands-off (low-risk) path:**
- The flow writes the risk score and decision (MR note/label).
- A CI job, `riskgate:enforce` on the MR or main pipeline, reads `.riskgate/policy.yml` and **performs the merge**
  using the entrant's PAT (masked, ideally hidden, CI variable).
  - The PAT needs scope `api`; it is a personal token, not a project token.
  - The merge is attributed to the human.
  - Disclose this honestly in the README. GitLab itself suggested labelling actions with the CI job link.
- Releases go through the `release:` keyword / Releases API with `CI_JOB_TOKEN`.
- Feature-flag flips via the API also need the PAT.
- Using the PAT for merges is the only option the GitLab team left open. It is **not explicitly blessed**
  (UNVERIFIED that judges see this as hands-off). Frame it as "the policy engine merges", with the human never
  touching anything.

**Trigger rule reminder** (from the task context; consistent with gitdone's note "It does not call another flow,
because GitLab does not allow that"): a flow or service account cannot trigger another flow, and triggers need a
human-caused event. A CI job running with the human's PAT starts flows as that human, which is how `shipmill`
plans to chain flows (UNVERIFIED that this counts as human-caused for event triggers).

---

## 6. Other known issues and gotchas

- **Agent session pages** `/-/automate/agent-sessions/<id>` return **404 to anonymous users** (VERIFIED with
  curl today). The public MR page, the pipelines page and flow-authored notes (GraphQL) are visible anonymously.
  A participant asked whether judges can see flow comments when logged out (they saw 401s); unanswered.
  Mitigation:
  - Make every agent step post a note with its evidence.
  - Add screenshots or exported session logs to the repo and video.
  - (The REST notes API needs auth on gitlab.com in general: `GET /projects/278964/issues/1/notes` → 401, so it
    is not hackathon-specific.)
- **The flow service account is named `ai-<flow-name>-gitlab-ai-hackathon`.** Examples seen:
  `ai-earned-autonomy-gitlab-ai-hackathon`, `ai-release-captain-gitlab-ai-hackathon`. The foundational developer
  flow appears as `duo-developer-gitlab-ai-hackathon`. The suffix is the **top-level group**
  (`gitlab-ai-hackathon`), not your subgroup.
- **Every flow start posts two notes**: "✅ <Flow> has started. You can view progress here." and "started session
  [N](…) triggered by @user". Expect noisy threads; good for evidence.
- **AI Catalog definition size limit of 64 KiB** (Feb 2026 Grand Prize winner LORE: "Full prompts are 87 KiB.
  Condensed to 31 KiB for catalog"). UNVERIFIED for the current version, but keep flow YAML compact and add a CI
  size check like LORE did.
- **GitLab auto-links `#N`** in notes to issues/MRs (LORE used `LORE-MEMORY-001` to avoid this). Use ids like
  `RG-0001` in ledger notes.
- **Duo agents could not write to the wiki** (LORE, Feb 2026). UNVERIFIED now.
- **Narrow tool sets per agent.** Launch Control found 5 tools per agent the sweet spot; broad tool sets caused
  "rambling, unfocused evaluations with hallucinated findings" and more tokens. Stayed Shipped saw its flow
  "hallucinated the run date", so supply dates and inputs explicitly.
- **Contributor-site UI wording**: "Add agents and flows through the UI of your provisioned project under
  **Automate → Agents**". The docs say **AI > Flows → New flow**, then **Managed** tab → Enable → choose project
  and triggers, and triggers live under the flow's **Trigger conditions**. Expect either label.
- **Custom-flow docs roles**: creating or enabling a flow nominally needs Maintainer/Owner. Hackathon entrants
  rely on the custom permissions instead. If something fails, post the exact error in the onboarding issue; the
  team asked for that.
- **GitLab Duo Chat custom agent / skills**: project-level skills live in `skills/<skill-name>/SKILL.md` with
  required `name` and `description` front-matter. "Start a **new** conversation or flow each time you change
  `SKILL.md`." (contributors page)
- **Participant template file format** (AI Catalog sync style), from https://gitlab.com/gitlab-ai-hackathon/project-templates/participant-template:

```yaml
# flows/flow.yml.template
name: "AI Hackathon Flow"
description: "A flow to..."
public: true
definition:
  version: v1
  environment: ambient
  components:
    - name: "my_agent"
      type: AgentComponent  # Options: AgentComponent, DeterministicStepComponent
      prompt_id: "my_prompt"
      inputs:
        - "context:goal"
      toolset: []  # see https://gitlab.com/components/ai-catalog/-/blob/main/tool_mapping.json
      ui_log_events:
        - on_agent_final_answer
        - on_tool_execution_success
  prompts:
    - prompt_id: "my_prompt"
      name: "My Agent Prompt"
      prompt_template:
        system: |
          Only reply with "I'm a placeholder agent, please change my prompt"
        user: |
          {{goal}}
        placeholder: history
      unit_primitives: []
      params:
        timeout: 180
  routers:
    - from: "my_agent"
      to: "end"
  flow:
    entry_point: "my_agent"
```

```yaml
# agents/agent.yml.template
name: "AI Hackathon Agent"
description: "An agent to..."
public: true
system_prompt: |
  Only reply with "I'm a placeholder agent, please change my prompt"
tools: # https://gitlab.com/gitlab-community/gitlab-org/gitlab/-/blob/master/ee/lib/ai/catalog/built_in_tool_definitions.rb
  - read_file
  - read_files
```

  The template mentions a `DeterministicStepComponent` type alongside `AgentComponent`. Check it against the v1
  spec, since other research covers the schema.

---

## 7. "Get started with the Duo Agent Platform" quickstart (the "45-minute" step)

Source: https://docs.gitlab.com/user/get_started/get_started_agent_platform/ (doc source last changed
2026-10-07). Devpost calls it "Build your first agent … (45 minutes)". The page itself is a 5-step orientation;
the hands-on depth comes from the linked eight-part guide.

1. **Access GitLab Duo Chat.** Agentic Chat in the GitLab UI, IDEs, or the **GitLab Duo CLI**. It has project
   context (issues, MRs, commits, pipelines) and can propose and implement changes.
2. **Work with agents.** Three kinds:
   - Foundational agents (default; e.g. GitLab Duo Agent, planning, security)
   - Custom agents (team workflows such as review standards, compliance checks, deployment automation)
   - External agents (bring your AI provider; triggered from issues, epics, MRs)
3. **Use multiple agents together in a flow.** Example: "trigger a flow from a merge request, and the flow can
   do a security scan, review code, generate tests, and draft documentation." Foundational flows exist (software
   development flow in IDE; UI flows that convert or fix CI/CD pipelines). Custom flows are created and enabled
   via the **AI Catalog**. Triggers start flows automatically.
4. **Monitor and review agent activity.** Go to **AI > Sessions** in the project. Sessions give logs for
   debugging, learning and audit.
5. **Extend capabilities with integrations.**
   - GitLab Orbit (knowledge graph)
   - **MCP clients**: Duo connects to external MCP servers, which is RiskGate's Cloud Monitoring path
   - **MCP server**: external tools such as Claude Desktop or Cursor connect to GitLab

Eight-part tutorial ("Get started with GitLab Duo Agent Platform: The complete guide", published 2026-01-14,
updated 2026-05-27): https://about.gitlab.com/blog/gitlab-duo-agent-platform-complete-getting-started-guide/

| Part | Topic | URL |
|---|---|---|
| 1 | Intro, architecture, sessions, model selection | /blog/introduction-to-gitlab-duo-agent-platform/ |
| 2 | Agentic Chat | /blog/getting-started-with-gitlab-duo-agentic-chat/ |
| 3 | Agents: foundational, custom, external (incl. `AGENTS.md`) | /blog/understanding-agents-foundational-custom-external/ |
| 4 | Flows: multi-agent workflows | /blog/understanding-flows-multi-agent-workflows/ |
| 5 | AI Catalog: browse, enable, publish, visibility | /blog/ai-catalog-discover-and-share-agents/ |
| 6 | Monitor/manage/automate: session logs, **event-driven triggers** | /blog/monitor-manage-automate-ai-workflows/ |
| 7 | MCP: GitLab as MCP client and server | /blog/duo-agent-platform-with-mcp/ |
| 8 | Customizing: rules, `AGENTS.md`, agent skills, custom review instructions (`.gitlab/duo/mr-review-instructions.yaml`), MCP config, custom agents and flows | /blog/customizing-gitlab-duo-chat-rules-prompts-workflows/ |

The AI menu items named there are Sessions, Flows, Agents and Triggers.

A suggested 45-minute run-through for the team (our sequencing, not GitLab's):

| Minutes | Step |
|---|---|
| 0–5 | Open the provisioned `showcase` project → Duo Chat sidebar → new chat, ask about the repo |
| 5–15 | AI > Agents → New agent with 2–3 tools → test it in Chat by selecting it |
| 15–30 | AI > Flows → New flow → paste the participant `flow.yml.template` (v1, `environment: ambient`) → Create → Managed tab → Enable on the project with a **Mention** trigger |
| 30–40 | Mention the flow's service account in an issue → watch the `duo_workflow` pipeline and the session under AI > Sessions |
| 40–45 | Check the flow's notes are visible logged-out; note credits consumed if visible |

---

## 8. Judge-taste signals from previous GitLab hackathons

### Feb–Mar 2026 "GitLab AI Hackathon" ($65k)

Source: https://gitlab.devpost.com/, winners update https://gitlab.devpost.com/updates/41783-meet-the-winners.

Overlapping judges with today: **Lee Tickett, Mattias Michaux, Rajesh Agadi, Luca Chun Lun Lit**.
Criteria then: Tech Implementation / Design & Usability / Potential Impact / Quality of Idea.
"Chat alone won't qualify. We want to see agents that react to triggers and take action."

Winners:
- **Grand Prize: LORE**.
  - Judges' summary: "eight agents with a router that sends each question to the right agent, logic to prevent
    circular loops in the knowledge graph, a visual dashboard, and carbon tracking."
  - Also: 43 tests, and CI with YAML validation, catalog size checks, pytest, AI Catalog sync on tags and Pages.
  - A strong narrative opening (a concrete outage story) and a distinct agent "voice".
- **Most Technically Impressive: Time-Traveler**.
  - 8 agents; MR-level "shadow clone" of the production stack on a GCP VM via an MCP bridge; migration risk
    scoring; smoke tests.
  - "Everything lands on the MR" (every agent posts a comment).
- **Most Impactful: RedAgent**. Adversarial tool-call interception using Claude; a custom flow plus CI integration.
- **Easiest to Use: Launch Control.** **Direct prior art for RiskGate:**
  - Custom flow `.gitlab/duo/flows/release-evaluation.yaml` with Planner → Security Analyst → Compliance
    Analyst → Release Coordinator, each with 5 tools.
  - 11-signal weighted risk score with hard blockers.
  - `risk-matrix.yaml` / `release-policy.yaml` / `compliance-policy.yaml`, with GO ≤24, NEEDS_REVIEW 25–59,
    BLOCK ≥60.
  - Auto-opened remediation issues; React dashboard; green metrics.
  - Its "What's next" listed: pipeline event triggers, an **outcome feedback loop to auto-tune weights**,
    release trains, a policy marketplace.
  - https://devpost.com/software/launch-control-bgp8az
- Partner prizes:
  - Google: Gitdefender (grand), Aegis (runner-up)
  - Anthropic: GraphDev (grand), DocSync (runner-up)
- Green: GreenPipe. Honorable mentions include Compliance Sentinel and MR Compliance Auditor.

### June 2026 "GitLab Transcend Hackathon" (Orbit theme, $20k)

Recap by judge Mattias Michaux: https://about.gitlab.com/blog/gitlab-transcend-hackathon-orbit/

Scale: 1,576 registered, 265 showcase projects.

What organizers noticed:
- "70 teams built a 'what could this change break' tool".
- Projects in crowded categories stood out by beating many other teams **or by tackling something no one else
  tried**.

Winners:
- Tech Impl: **Sankofa**, then **Stayed Shipped** (runner-up).
  - Stayed Shipped is "the survival ledger for AI-authored code. Everyone measures whether a change is risky
    before it merges; Stayed Shipped measures whether it survived after."
  - Its traits: cohort accounting (AI vs human), **honest bounded claims** ("demonstrates the differential is
    measurable, not a claim about AI code quality"), and a contestation loop.
- Design: Carver / Marshal
- Impact: CrossCut / OrbitWeaver
- Idea: Transcend / Universal Agent OS

### Patterns that win with these judges

- A concrete pain story up front.
- Many specialised agents with **narrow toolsets**, routed coherently.
- **Every agent action leaves a note on the MR/issue** (auditability).
- Policy-as-code in YAML.
- Tests and CI that validate the agent configs themselves.
- A dashboard.
- Honest, bounded claims.
- Carbon/green metrics as a bonus.

---

## 9. Competitive landscape in THIS edition (public projects, 2026-10-09)

The parent group lists 338 public projects. Non-showcase entries relevant to RiskGate (all under
`https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/`):

| Project | Pitch (from description/README) | Overlap with RiskGate |
|---|---|---|
| `43101620/earned-autonomy` | "A delivery agent on GitLab that has to keep score before it is allowed to merge on its own." Before CI it records P(break main), scores with Brier skill and Platt recalibration, and maps to **assisted / supervised / hands-off** levels via `autonomy-policy.toml`. Public ledger on Pages. Two flows: main flow + `merge-on-approval.yml`. | **Very high**: autonomy levels driven by a risk number plus a ledger |
| `43073569/gitdone` | Issue (label `ship`) → Work-item-created trigger → one flow for plan/create/verify/package/secure → "Ready to merge" → human merge → CI releases with `CI_JOB_TOKEN` → Cloud Run staging/prod → `rollback-guard` (health + 5xx) → shifts traffic back. Has a stage table in the README. | High: Cloud Run + rollback + 9-stage table |
| `2870391/shipmill` | Issue-to-release by policy lanes (observe/propose/act). | Medium |
| `43143384/tamper-gate` | CI gate flagging agent MRs that weaken tests/CI. | Medium (gate signal idea) |
| `43106822/offbrief` | "runtime behavioral evidence gate" using production traffic. | Medium (monitor-driven gating) |
| `39253963/joule-thief` | Hands-off agents with energy-aware canary; files incidents on canary energy regression. | Medium (canary + incidents; green prize) |
| `37984866/falsify`, `43064720/field-tested`, `43060244/contract-keeper(-gate)`, `43060244/weekend-markets-data-diet`, `43059731/curb-cut`, `43185223/deadhand`, `41828448/carbontwin`, `7239454/repo-board` | Various gates/flows | Low to medium |

**Differentiation levers for RiskGate** (suggestions, not facts):
- **Enforce, don't just advise.** Launch Control stopped at a verdict note. RiskGate's policy engine actually
  merges, deploys, promotes, rolls back, and flips flags according to `.riskgate/policy.yml`.
- **Close the loop with runtime truth.** The Cloud Monitoring MCP gives canary SLO/burn-rate. Rollback writes back
  into the policy or ledger and demotes autonomy for similar changes. This is the feedback loop Launch Control
  listed as "next".
- Be explicit about **why hard signals and the LLM review are combined**, and how disagreements are handled.
- Use **supply-chain signals** (SBOM diff, cosign verification) as gate inputs. Nobody listed above does this.
- **Govern**: an auditable decision record per MR (Autonomy Ledger) plus a compliance/audit view.
- Keep claims bounded and honest (Stayed Shipped style). Plan an answer to "how is this different from Launch
  Control / earned-autonomy?" in the video and README.

---

## 10. Checklist derived from the above (for the build plan)

- [ ] Onboard on contributors.gitlab.com with the Devpost username. Wait for approval, then use
      `gitlab-ai-hackathon/transcend-october-2026/<id>/showcase` (public) as the submission repo.
- [ ] Add LICENSE (MIT) at the root on `main` so it shows in About.
- [ ] Create the custom flow(s) in AI > Flows. Enable them with **Mention** and **Assign reviewer** triggers
      first, since those are proven to work in this sandbox. Treat "MR approved" and "Pipeline …" triggers as
      UNVERIFIED until tested.
- [ ] Merge, release and feature-flag actions run in CI jobs:
  - PAT (masked, hidden) for merge and notes
  - `CI_JOB_TOKEN` for releases, deployments and environments
- [ ] Terraform/OpenTofu backend = **GCS bucket**, not GitLab-managed state.
- [ ] GCP credentials as CI variables. Deploy from `main` (tags can't be protected by us). Prefer Workload
      Identity Federation if possible (gitdone uses it).
- [ ] Human gates for supervised/assisted: a `when: manual` job, or a human mention of the flow service account.
      Native MR approval of flow-authored MRs is currently broken for entrants.
- [ ] Every agent step posts a public note with evidence. Screenshots of sessions go in the README (sessions
      404 for anonymous users).
- [ ] README stage-by-stage evidence table (9 stages) with links.
- [ ] GCP live URL public and up until ~2026-11-16. Put the deployment code in the repo for the +0.2 bonus.
- [ ] Video < 3:00, narrated, English. Show the full loop running, who it's for, and why. YouTube Public/Unlisted.
      Upload by about Oct 25.
- [ ] At the deadline (2026-10-27 13:00 UTC), disable schedules, triggers and loops that write to the repo.
      Don't touch the repo or video until winners are announced.
- [ ] Optional: SCI-quantified green section, to opt in for Most Environmentally Impactful.
- [ ] Attend or watch the Build Session recording (2026-10-09 14:00 UTC) and the office hours (Oct 15, Oct 20).
      Ask there:
  - credits budget
  - "MR approved" trigger approvals
  - `HumanInputComponent` support
  - whether a PAT-driven merge counts as hands-off

---

## 11. Open questions (UNVERIFIED; ask in the onboarding issue, Discord or office hours)

1. Duo credit allocation per entrant and how to see the balance. "No credits remain" was seen 2026-10-08.
2. CI compute-minute quota for the group.
3. Is the group Premium or Ultimate? Are dependency scanning, container scanning, DAST, the vulnerability report
   and security policies available?
4. Which LLM the sandbox uses for custom flows (Owner-level setting on `gitlab-ai-hackathon`).
5. Is a merge executed by a CI job with the entrant's PAT acceptable as "hands-off" for judging?
6. Does the "Merge request approved" trigger work when approvals are impossible on flow-authored MRs?
   Is `HumanInputComponent` supported in custom flows here?
7. Can judges (logged-in non-members) see agent session pages?
8. Can entrants create additional **public** projects in their subgroup, or only use `showcase`?
9. Is GitLab Orbit enabled for the hackathon group?
10. How do teammates get access to a subgroup?
