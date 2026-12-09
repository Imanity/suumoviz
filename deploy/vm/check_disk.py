import shutil

if shutil.disk_usage("/var/lib/suumoviz").free < 500 * 1024**2:
    raise SystemExit("SuumoViz crawl stopped: less than 500 MiB free; expand the data disk.")
