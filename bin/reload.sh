#!/bin/bash
# Manual loop: reload the roster workbook, then the live stat update, then wait an hour.
# Production runs those commands as scheduled jobs. The npl-reload worker runs
# bin/run_scheduled_jobs.sh instead of this script.

while [ 1 ]; 
do
    # start time
    date +"%H:%M:%S"

    time django-admin reload_sheets
    time django-admin live_update

    # end time
    date +"%H:%M:%S"

    sleep 3600
done