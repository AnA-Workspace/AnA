# Branchless read-only workers

Use a read-only worker to trace committed code, research local Git history, or review a committed change. The lead can call `delegate.run_task` with these arguments.

```json
{
  "title": "라우팅 코드 검토",
  "prompt": "Review commit abc1234 against its parent. Cite the files and lines behind each finding.",
  "profile": "reviewer",
  "read_only": true,
  "tier": "Extra"
}
```

Select `explorer`, `researcher`, or `reviewer`. The profile supplies its usual default tier and an explicit tier takes priority. Omit `branch`, `workspace_id` and `verify`. Regular tasks still require a branch. Use `needs` for prerequisite tasks, `control_task` to revise or cancel an active task, and `run_task(task_id=...)` to inspect its result. A revision starts a fresh model request. Reassign interrupted investigations from their saved requirements.

The selected route must be a Codex rung with an explicit OpenAI Responses API model that supports function calling. ANA uses the server environment variable `ANA_READ_ONLY_OPENAI_API_KEY` and calls the OpenAI API directly with response storage disabled. It uses the selected model and effort without invoking Codex CLI. The default routing puts Codex in `Extra` and may pick a different provider if that route is unavailable, so check the configured tier before assigning work. A missing key, unsupported route, workspace container, or API failure stops the task. [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling)

The worker can list, read and search committed files, inspect Git history, and compare commits in the lead's local repository. Reads default to the commit pinned at the start of each revision. Give the worker explicit refs for review targets on other branches. A prerequisite's commit and report can be supplied as evidence without merging its changes. Each revision has a five-minute wall limit and up to 12 tool calls. Successful reports are recorded as `integrated` with `read_only_head`, the model route and revision. There is no worker checkout to merge or retire.

The model receives the task, prerequisite evidence, and results from the five Git read functions. The runtime rejects paths outside the repository, skips common credential paths, and redacts registered secret values. It reads Git objects without following checkout symlinks or submodules. Commit only material approved for the API provider. Credential path filtering cannot identify every secret embedded in source or commit messages. The worker has no shell, Git writes, uncommitted files, external web access, arbitrary MCP tools, CLI sessions, project CLI overrides or nested delegation.
