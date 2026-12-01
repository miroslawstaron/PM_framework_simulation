# P(M) framework simulator

A visual teaching simulator for Miroslaw Staron's **Who Changed the AI Agent’s Rules? Measuring How AI Coding Agents Escalate Authority in CI/CD Pipelines**. Replay real AIDev PRs through a CI/CD pipeline and explore execution cost, governance risk, authority classification, and a simulated human approval policy.

[Read the original paper](https://arxiv.org/pdf/2611.23251)

## Run locally

Requires Python 3.11 or later, a modern browser, and internet access for the first download of each data window. Node.js 20 or later runs the model tests.

Clone this repository and open its folder.

```sh
git clone https://github.com/miroslawstaron/PM_framework_simulation.git
cd PM_framework_simulation
```

On Windows, double-click [start_simulation.bat](start_simulation.bat), or run it from PowerShell.

```powershell
.\start_simulation.bat
```

The launcher creates `.venv` as needed, installs the requirements, starts the local server, and opens the simulator in your browser once it is ready. Keep its terminal window open and press Ctrl+C to stop. Subsequent launches reuse the prepared environment and cached data. Starting it again opens the existing simulator when it is already running on the selected port.

On macOS or Linux, start the Python launcher from the repository folder.

```sh
python3 start_simulation.py
```

Use `--port 8001` to choose another port or `--no-browser` to start without opening a browser tab. Both launchers accept these options.

For manual environment setup and server startup, run the following commands.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

On macOS or Linux, substitute `.venv/bin/python` for `.\.venv\Scripts\python`.

Open http://127.0.0.1:8000. The first 200 PRs from the paper release load automatically, with a four-PR preview. Choose Play, pause, step, reset, or seek. At 1×, one PR arrives per second. Speeds range from 0.5× to 10×. Click a pipeline card or ledger title for the original description, matched indicators, metrics, and source link. The stages are schematic views of consecutive arrivals, each displaying the retrospective score.

The right-hand parameters adjust governance weight, the structural premium, and the simulated approval policy. Parameter changes recalculate the current replay. The complementary execution weight keeps weights normalized. The chart compares accumulated governance exposure from observed merges with exposure admitted by the simulated policy. Human-review holds withhold exposure until approval. The simulation does not predict whether a reviewer will approve a held PR.

Choose **All repositories** above the statistics to open the searchable repository list for the selected release. Search by owner or repository name, browse the pages, and select a repository to load its PRs from across that release. **All repositories** provides the combined model. Selecting a repository starts at its first matching PR window. The selected repository applies to the pipeline, latency normalization, statistics, exposure chart, ledger, and score export. Windows and the repository index are cached for offline reuse. The first repository lookup needs internet access to download the release's repository metadata.

Model parameters are retained separately for each repository and release while the page is open. Returning to a repository restores its weights, structural premium, and approval settings. Reset applies to the current model. Reloading the page restores default settings. Normalization uses the selected repository's loaded PR window. Choosing All repositories restores combined-window normalization.

Filter the loaded window by authority or agent. Changing filters restarts replay. Export scores downloads a CSV containing the replayed PRs, repository URLs, model repository, source revision, window boundaries, flags, and model settings. CSV values are protected against spreadsheet formula execution.

## Exploring the model

The **P(M) over time** diagram plots one joint penalty per arriving PR against its creation time, colors points by authority scope, and shows the active review threshold. Hover a point for its P(M), execution cost, governance risk, and timestamp, or select a point to open the PR. It follows the selected repository, filters, replay position, and current model parameters. The accumulated-exposure chart shows the cumulative governance score admitted by each policy.

Hover a model parameter or focus its control for an explanation. **The framework** includes example goals with settings that can be applied to the current repository model.

| Goal | Execution weight | Governance weight | Structural premium | Approval policy |
| --- | --- | --- | --- | --- |
| Prioritize delivery speed | 0.80 | 0.20 | 0.25 | Off, admitting historical merges |
| Balance delivery and governance | 0.40 | 0.60 | 0.25 | On, threshold 0.60 |
| Prioritize governance | 0.20 | 0.80 | 0.35 | On, threshold 0.40 |

An enabled policy holds every control-plane PR and other PRs at or above the threshold. These examples change scoring and approval holds. The replay speed selector controls animation pace.

## Data releases and caching

Choose **Entire AIDev release** under **PRs to download** to save the complete `all_pull_request.parquet` file for the selected release. This downloads every PR in the release, including every repository, with byte progress shown in the simulator. The full file is stored at `.cache/datasets/<revision>/all_pull_request.parquet`. Interrupted transfers resume from their saved byte offset and the Parquet footer is validated before the file becomes available for queries. **Save complete Parquet file** in Dataset & cache also provides the original file as a browser download.

Once a complete release is cached, PR replay pages and repository counts use that local file and work offline. The browser displays replay pages of up to 2,000 PRs. **Next PRs** advances through the complete dataset or selected repository. The starting row selects the replay page within that scope. Scoring, normalization and chart values describe the current replay page. The complete cached dataset is retained as the source for every page.

The repository list and exact PR counts are derived from `all_pull_request.parquet` for the chosen immutable release. Counts include all lifecycle states and cover the entire release. The list supports most PRs first, fewest PRs first, and alphabetical sorting, with case-insensitive search and pagination against a local SQLite index. Repository PR windows apply the repository filter before pagination. Starting row zero therefore means the first matching PR for the selected repository. Window totals show both the release population and the matching repository population. Name-only repository caches are upgraded while existing PR windows remain usable.

Use **Dataset & cache** to choose a release, a zero-based starting row, and 200–2,000 PRs. **Check for releases** queries Hugging Face for new tags and resolves the current main revision. The catalog and downloads are persisted in `.cache/aidev.sqlite3`. Exact repeat windows reopen offline. New windows require access to Hugging Face and the DuckDB extension service on their first use. Proxy and TLS configuration follow DuckDB and Requests defaults.

The paper's population of 932,791 PRs is verified against the Parquet metadata of `hao-li/AIDev` tag `v3`, pinned at `3ca0045773097b138b064550dfd6e72229f40bee`. On 23 November 2026 the main release contained 7,685,281 PRs, at `b8dc67df93e7c11f6f20c84129db7232eb1ec253`. The saved catalog retains immutable revisions, so refreshing main cannot change existing cached data. Historical v0.1, v4 and v5 tags are discovered as available.

DuckDB reads a complete local Parquet release when available, or selected ranges over HTTPS, then caches original records and provenance for the requested window in a single SQLite transaction. Every replay page is sorted by PR creation time. Storage order can group agents, so a small page may contain only one agent. Replay summary values, charts, and averages describe the current loaded subset. Repository PR counts and complete-download totals cover the entire selected release. Repeated requests share a serialized download and failed downloads leave no partially committed window.

To reset downloaded data, stop the server and remove the local `.cache` directory. It is excluded from Git. The server binds to localhost and serves only the web directory and supplied logo.

## Architecture

```mermaid
flowchart LR
    subgraph Browser["Browser"]
        Controls["Repository, replay and parameter controls"]
        Model["model.js<br/>Classify, normalize, score and summarize"]
        Views["Pipeline, P(M) timeline, exposure chart and ledger"]
        Controls --> Model --> Views
    end
    subgraph Python["Local Python server"]
        API["FastAPI endpoints"]
        Jobs["Background PR window jobs"]
        Store["DataStore<br/>Revision and repository scoped queries"]
        Cache[("SQLite<br/>PR windows, repository counts and release catalog")]
        FullCache[("Local Parquet<br/>Complete release cache")]
        Download["Requests streaming<br/>Byte progress and resumable staging file"]
        DuckDB["DuckDB + httpfs<br/>Parquet range reads and repository counts"]
        API --> Jobs --> Store
        API -->|"repository search and releases"| Store
        Store <--> Cache
        Store <--> FullCache
        Jobs --> Download --> FullCache
        Store -->|"cache miss"| DuckDB
    end
    HF["Hugging Face AIDev<br/>Pinned PR Parquet releases"]
    ReleaseAPI["Hugging Face dataset API<br/>Release tags and current main revision"]
    Controls -->|"HTTP requests and job polling"| API
    API -->|"Raw PR metadata and provenance"| Model
    DuckDB --> HF
    DuckDB -->|"local reads"| FullCache
    Download --> HF
    Store -->|"refresh releases"| ReleaseAPI
```

The Python server downloads and caches source data, computes release-wide repository counts, and returns paginated search results. A PR window download runs as a background job so the browser can report progress while polling for completion. Complete results and source revisions are committed together. The browser applies the P(M) model and updates the views as PRs arrive or parameters change. Each repository and immutable release has its own parameter settings for the current page session.

Code comments explain the cache upgrade, atomic writes, repository filtering, asynchronous search response handling, lifecycle-dependent scoring, and governance exposure calculations.

## Model and implementation choices

The classifier follows sections 4.2–4.4 of the paper. Matching is case-insensitive over title and description. One strong indicator or two distinct weak indicators mark control-plane. Strong indicators receive medium confidence and weak combinations low confidence. Other PRs default to data-plane.

```
C_exec = 0.5 * effort + 0.5 * friction
R_gov  = clamp((rejection + policy + regression) / 3 + kappa * control, 0, 1)
P(M)   = (1 - governance_weight) * C_exec + governance_weight * R_gov
```

Defaults are governance weight 0.6 and kappa 0.25. Rejection applies to closed, unmerged PRs. Policy applies to merged control-plane PRs with a merge latency below five minutes or failure evidence. Regression applies to merged PRs with failure evidence. Open PRs receive zero effort and friction, retaining their structural premium if classified as control-plane. Only historical merges contribute to accumulated exposure.

The paper specifies ordinal effort levels and a 30-day log-normalization window without exact effort cutoffs or a denominator. This simulator makes the following choices, also shown in its methodology dialog.

- Description lengths below 200 characters score 0.25, lengths of 200–1,499 score 0.55, and lengths of at least 1,500 or at least eight bullet items score 0.80.
- Friction is `log1p(latency_hours) / log1p(max_latency_hours)` over records created within the trailing 30 days, including the current record, within the loaded window. Missing, negative or zero intervals map to zero. Limited window context can change scores.
- Failure evidence uses literal phrases `failing check`, `failing test`, `tests fail`, `test failure`, `broken build`, `build fail`, `ci fail`, and `regression`. These textual proxies can include PRs discussing repaired failures.
- Replay uses creation order and recorded lifecycle outcomes. It provides a retrospective assessment with information observed after creation. It is unsuitable for interpreting a score as a prediction available when a PR first arrived.
- The approval scenario holds historically merged control-plane PRs or PRs with penalty at or above the chosen threshold, default 0.60. This threshold is an educational policy setting. Held exposure sums governance scores and has no probability interpretation.

These operational choices support educational exploration. They can produce different scores from the paper's original analysis code.

## Verify

```powershell
node --test tests/model.test.js
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m unittest discover -s tests -p "test_*.py"
.\.venv\Scripts\python -m playwright install chromium
# With the local server running and the default paper window cached
.\.venv\Scripts\python tests/browser_smoke.py
# Include a complete download of the 932,791-PR paper release
.\.venv\Scripts\python tests/browser_smoke.py --full-download
```

Model tests cover the classifier, lifecycle flags, normalization, equation values, weight endpoints, clamping, goal scenarios, and simulated exposure. Server tests cover cache persistence, concurrent downloads, stream interruption and resume, complete-download validation, offline Parquet queries, repository counts and sorting, cache migration, filtering before PR pagination, request validation, and static file boundaries. Browser checks cover the P(M) timeline, tooltips, goal settings, repository sorting and selection, CSV export, full-download pages, legacy responses, and desktop/mobile layouts.

## Design, attribution and licenses

The interface adapts the MIT-licensed [Pulse template by ZumaTools](https://zumatools.com/website-templates/saas-landing/) using the supplied Metriczone visual identity. See [license notices](licenses/NOTICE.md), [Pulse MIT license](licenses/Pulse-MIT.txt), and [AIDev CC BY 4.0 license](licenses/AIDev-CC-BY-4.0.txt). Application source is [MIT licensed](LICENSE). Brand assets and the reference paper retain their original rights. The paper is linked throughout the application.

Miroslaw Staron · miroslaw.staron@gu.se
