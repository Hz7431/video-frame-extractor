"""Gunicorn configuration for the 2 vCPU / 2 GB Aliyun instance.

Only one worker is allowed: task progress, compression workers, login
rate-limiting and cleanup threads all live inside the process.  A second
worker would fork a second copy of that in-memory state.
"""
bind = '127.0.0.1:8000'
workers = 1
threads = 4

timeout = 600
graceful_timeout = 30
keepalive = 5

accesslog = '-'
errorlog = '-'
loglevel = 'info'

proc_name = 'video-frame-extractor'
