# Team interfaces

These tools manage coordination metadata, not scene interpretation. They impose no
mandatory decomposition, role, reviewer, category list or geometry count.

## State and time

Root: `python tools/team.py status`.
Worker: `python tools/worker.py --worker NAME python tools/team.py status`.
For entity versions, use local `tools/team.py catalog --id ENTITY` or paginated
`tools/team.py catalog --offset 0 --limit 20` (through the worker wrapper when applicable).
Status includes the shared deadline, remaining time, task revisions and catalog
revisions. Each worker command refreshes that worker's snapshot with its own
assignments and the shared catalog. The coordinator also sees published worker reports.

## Short, revisable tasks

First create the private worker runtime and publish a task message as in the
coordinator guidance. Make an order JSON in root work/:

```json
{"id":"inspect_a","worker":"a1","expected_revision":0,
 "message":"work/agents/a1/messages/from_root/PUBLISHED.md",
 "kind":"analysis","independent_review":false,"depends_on":[],"status":"assigned"}
```

Run `python tools/team.py task --file work/order.json`; then send its returned
path, task ID and revision with the native spawn/message/follow-up tools. Actual
scope, relevant input paths, expected results and timing go in the message body.
Kinds are free form; for optional review use a suitable kind and
independent_review=true. Initial native spawn uses fork_turns="none".
For updates, publish the new instruction and set expected_revision to the current
revision. Owner/scope/dependencies/status can change; history remains. Dependencies
are visible planning metadata, not an automatic scheduler. A task cancellation
is metadata: explicitly interrupt/end a native worker if desired and stop its
private Rhino through the wrapper. Do not infer interruption from cancellation.

Worker report:
`python tools/worker.py --worker a1 python tools/message.py --kind result --file work/report.md --reply-to RECEIVED_PATH --task inspect_a --task-revision 1 --state ready --artifact handoff/result.json`
Repeat --artifact for multiple files. The task version prevents old handoffs from
being mistaken for the current assignment. Report ready/blocked/etc truthfully.
The root checks file hashes and content before treating a result as usable.

## Stable entities and candidate changes

An entity is any contribution (e.g. component, measurement, analysis finding or
file), with a stable ID chosen by the coordinator/team. No benchmark category is
prescribed. For modeled components, preserve the entity ID in native object
metadata where supported, or include an explicit object locator in the value.
This links the inventory to actual components without prescribing a CAD format. A worker writes this draft in its own directory:

```json
{"changes":[{"id":"entity_a","base_revision":0,"operation":"upsert",
 "value":{"category":null,"evidence":[{"kind":"observation","source":"input/FILE","finding":"Describe the supporting observation"}],
 "unresolved":["Describe unresolved interpretation"],"artifacts":["handoff/candidate.json"]}}]}
```

Run local `tools/team.py propose --file work/proposal_draft.json` through the
worker wrapper. Candidates are copied into the worker's proposal directory; the
returned path and hash go in its published reply. Draft/artifact paths are local
to the author workspace. Use batches for many entities or shared model artifacts.
For existing IDs, use the current base_revision from the assignment/status.
Operation remove creates a versioned tombstone. The coordinator may also propose
its own contributions with the same interface.

Root acceptance:
`python tools/team.py accept --proposal work/agents/a1/work/proposals/ID/proposal.json --sha256 HASH`
All changes in a proposal are accepted together only after source/hash/revision
checks. Nothing changes Rhino automatically. The catalog records selected until
the coordinator actually integrates it. Rejecting a proposal means leaving it
unaccepted; the source remains archived.

After rebuilding/checking and saving root artifacts, write:
```json
{"entities":[{"id":"entity_a","revision":1}],"artifacts":["output/MODEL.3dm"]}
```
Run `python tools/team.py integrated --file work/integration.json`.
This is a root declaration bound to artifact hashes, not automatic proof of
entity-to-model equivalence. Re-record affected entries if final artifacts change.

## Records and boundaries

work/team/state.json keeps task/catalog versions and history. Worker proposals,
message bodies/receipts and candidate snapshots stay in their own workspace.
Root-only mutation and worker-local writing are helper/protocol boundaries over
shared OS permissions. Native message bodies may remain encrypted; file integrity
audits do not prove every native message complied. No GT or score is exposed.
