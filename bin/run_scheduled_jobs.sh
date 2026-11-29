#!/bin/bash
# Every 60 seconds, run the jobs that are due in the admin.
# The npl-scheduled-jobs App Platform worker runs this script.

while [ 1 ];
do
    date +"%H:%M:%S"
    django-admin run_scheduled_jobs
    date +"%H:%M:%S"
    sleep 60
done
