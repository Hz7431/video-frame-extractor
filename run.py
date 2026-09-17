#!/usr/bin/env python3
"""Standalone runner: python run.py"""
import os
from app import create_app

app = create_app()

if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', '5000'))
    debug = os.environ.get('DEBUG', 'true').lower() == 'true'
    print(f' * Video Frame Extractor running on http://{host}:{port}')
    app.run(host=host, port=port, debug=debug, threaded=True)
