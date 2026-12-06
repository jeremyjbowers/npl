#!/bin/bash
# Every hour, reload the roster workbook, then the live stat update.
# The npl-reload App Platform worker runs this script.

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