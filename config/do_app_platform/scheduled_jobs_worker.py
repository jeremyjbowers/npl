"""App Platform workers that sit beside the web service.

App-level env vars (database, settings module, Spaces keys) apply to both,
so these dicts have none.

``npl-scheduled-jobs`` ticks the admin scheduler every minute.
``npl-reload`` runs ``bin/reload.sh``, which reloads the roster workbook
every hour.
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

RELOAD_WORKER = {
    "name": "npl-reload",
    "github": {
        "repo": "jeremyjbowers/npl",
        "branch": "main",
        "deploy_on_push": True,
    },
    "run_command": 'sh -c "./bin/reload.sh"',
    "source_dir": "/",
    "environment_slug": "python",
    "instance_size_slug": "apps-d-1vcpu-1gb",
    "instance_count": 1,
}


def _replace(existing, component):
    kept = []
    for worker in existing or []:
        if worker.get("name") == component["name"]:
            continue
        kept.append(worker)
    kept.append(copy.deepcopy(component))
    return kept


def workers_for_spec(existing):
    """The scheduler worker, with any previous copy of that component replaced."""
    return _replace(existing, SCHEDULED_JOBS_WORKER)


def with_reload_worker(existing):
    """The hourly roster reload, with any previous copy of that component replaced."""
    return _replace(existing, RELOAD_WORKER)
