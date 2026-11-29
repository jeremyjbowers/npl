"""App Platform worker that ticks the admin scheduler every minute.

This component sits beside the web service. App-level env vars (database,
settings module, Spaces keys) apply here, so this dict has none.
"""

import copy


SCHEDULED_JOBS_WORKER = {
    "name": "npl-scheduled-jobs",
    "github": {
        "repo": "jeremyjbowers/npl",
        "branch": "main",
        "deploy_on_push": True,
    },
    "run_command": 'sh -c "./bin/run_scheduled_jobs.sh"',
    "source_dir": "/",
    "environment_slug": "python",
    "instance_size_slug": "apps-d-1vcpu-1gb",
    "instance_count": 1,
}


def workers_for_spec(existing):
    """The scheduler worker, with any previous copy of that component replaced."""
    kept = []
    for worker in existing or []:
        if worker.get("name") == SCHEDULED_JOBS_WORKER["name"]:
            continue
        kept.append(worker)
    kept.append(copy.deepcopy(SCHEDULED_JOBS_WORKER))
    return kept
