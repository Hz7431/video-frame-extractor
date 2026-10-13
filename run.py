#!/usr/bin/env python3
"""
Standalone runner: ``python run.py`` (or the frozen VideoFrameExtractor.exe).

Frozen-exe behaviour (PyInstaller):
  * data folder lives next to the exe, not inside the _MEIPASS temp dir;
  * debug mode / reloader default to OFF (the reloader cannot re-exec
    a frozen executable);
  * binds to 127.0.0.1 by default instead of exposing 0.0.0.0;
  * picks the first free port at/after PORT (5000 by default) so a
    double-clicked exe never dies with "address already in use";
  * opens the default browser at the app URL once the server is up.

Environment variables (all optional): PORT, HOST, DEBUG, DATA_FOLDER,
OPEN_BROWSER (1/0; defaults to 1 when frozen, 0 otherwise).
"""
import os
import sys
import threading
import webbrowser

IS_FROZEN = bool(getattr(sys, 'frozen', False))


def main() -> None:
    # Imported lazily so ``import run`` in tests stays side-effect free.
    from app import create_app
    from app.utils.server import parse_port, resolve_server_port

    env = os.environ
    default_host = '127.0.0.1' if IS_FROZEN else '0.0.0.0'
    host = env.get('HOST', default_host)
    preferred = parse_port(env.get('PORT'), default=5000)
    port = resolve_server_port(preferred)

    # The werkzeug reloader re-executes the interpreter, which is
    # impossible inside a frozen exe - default debug off when frozen.
    default_debug = 'false' if IS_FROZEN else 'true'
    debug = env.get('DEBUG', default_debug).lower() == 'true'

    app = create_app()
    data_folder = app.extensions['frame_extractor'].settings.data_folder

    display_host = '127.0.0.1' if host in ('0.0.0.0', '') else host
    url = f'http://{display_host}:{port}'

    print('=' * 62)
    print('  视频帧提取器  Video Frame Extractor')
    print(f'  访问地址 : {url}   （浏览器未自动打开时请手动访问）')
    print(f'  数据目录 : {data_folder}')
    if port != preferred:
        print(f'  提示     : 端口 {preferred} 被占用，已自动改用 {port}')
    print('  退出     : 在本窗口按 Ctrl+C，或直接关闭窗口')
    print('=' * 62)

    open_browser = env.get('OPEN_BROWSER', '1' if IS_FROZEN else '0') != '0'
    if open_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()

    try:
        app.run(host=host, port=port, debug=debug, threaded=True,
                use_reloader=debug)
    except KeyboardInterrupt:
        pass
    print('\n服务已停止，再见。')


if __name__ == '__main__':
    main()
