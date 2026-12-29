# reportbot
one script, massreport.py, that loads a pool of reporter accounts (cookies + csrftoken + device_id), rotates proxies and devices, and fires the report endpoint with a browser-grade header set; without a per-reporter device_id, per-reporter proxy and 8–20 s pacing, Instagram dedupes your reports and the target never gets banned whatever the count. A
