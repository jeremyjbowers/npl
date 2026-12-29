#!/bin/bash
# Manual loop: the live stat update, then wait an hour.
# The roster workbook reload (reload_sheets) is retired; see
# npl/deprecated/sheet_loaders/README.md. Production runs live_update as a
# scheduled job. The npl-reload worker runs
# bin/run_scheduled_jobs.sh instead of this script.

while [ 1 ]; 
do
    # start time
    date +"%H:%M:%S"

    time django-admin live_update

    # end time
    date +"%H:%M:%S"

    sleep 3600
done