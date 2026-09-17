#!/usr/bin/env python3
"""
Video Frame Extractor - Runner
Standalone usage: python run.py

To integrate as a submodule in an existing Flask app:
    from app import create_app
    app = create_app()

Or register the blueprint directly:
    from app.routes import frame_extractor_bp
    your_app.register_blueprint(frame_extractor_bp, url_prefix='/video-frames')
"""
import os
from app import create_app

app = create_app()

if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', 5000))
    debug = os.environ.get('DEBUG', 'true').lower() == 'true'

    print(f"""
╔══════════════════════════════════════════════════════════════╗
║           Video Frame Extractor for ML Training              ║
╠══════════════════════════════════════════════════════════════╣
║  Running on: http://{host}:{port:<39}║
║  Mode: {'DEBUG' if debug else 'PRODUCTION':<53}║
║                                                              ║
║  Features:                                                   ║
║   • Smart frame selection (blur/motion rejection)            ║
║   • Real-time progress with ETA                              ║
║   • History with ZIP download                                ║
║   • Responsive design (mobile/tablet/desktop)                ║
╚══════════════════════════════════════════════════════════════╝
    """)

    app.run(host=host, port=port, debug=debug, threaded=True)
