"""The App Platform worker that ticks the admin scheduler.

The live component is named npl-reload. It runs bin/run_scheduled_jobs.sh
every minute, which runs whatever jobs are in the admin, recurring or
one-off. The hourly roster workbook reload is one of those jobs.

App-level env vars (database, settings module, Spaces keys) apply here,
so this dict has none. There is one worker. A leftover npl-scheduled-jobs
component is the same runner and is dropped.
"""

import copy


RUN_COMMAND = 'sh -c "./bin/run_scheduled_jobs.sh"'

NPL_RELOAD_WORKER = {
    "name": "npl-reload",
    "github": {
        "repo": "jeremyjbowers/npl",
        "branch": "main",
        "deploy_on_push": True,
    },
    "run_command": RUN_COMMAND,
    "source_dir": "/",
    "environment_slug": "python",
    "instance_size_slug": "apps-d-1vcpu-1gb",
    "instance_count": 1,
}

# This helper owns both names. npl-scheduled-jobs was the unused spec
# component. The live worker is npl-reload.
_RUNNER_NAMES = {"npl-reload", "npl-scheduled-jobs"}


def workers_for_spec(existing):
    """One jobs runner, named npl-reload. Other workers stay."""
    kept = []
    for worker in existing or []:
        if worker.get("name") in _RUNNER_NAMES:
            continue
        kept.append(worker)
    kept.append(copy.deepcopy(NPL_RELOAD_WORKER))
    return kept
