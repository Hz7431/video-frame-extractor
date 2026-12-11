#!/usr/bin/env python3
"""
Standalone runner: ``python run.py`` (or the frozen VideoFrameExtractor.exe).

Frozen-exe behaviour (PyInstaller):
  * data folder lives next to the exe, not inside the _MEIPASS temp dir;
  * binds to 127.0.0.1 by default instead of exposing 0.0.0.0;
  * picks the first free port at/after PORT (5000 by default) so a
    double-clicked exe never dies with "address already in use";
  * opens the default browser at the app URL once the server is up.

Debug mode is OFF by default (also for a source checkout): it enables the
werkzeug reloader, which restarts the server on every .py change and would
interrupt every extraction that is currently running.

Environment variables (all optional): PORT, HOST, DEBUG, DATA_FOLDER,
OPEN_BROWSER (1/0; defaults to 1 when frozen, 0 otherwise).
"""
import os
import sys
import threading
import webbrowser

IS_FROZEN = bool(getattr(sys, 'frozen', False))


def main() -> None:
    # Print a banner immediately so a double-clicked exe never looks hung.
    print('=' * 62)
    print('  视频帧提取器  Video Frame Extractor')
    print('  正在启动服务…（首次启动约需 3~10 秒，请稍候）')
    print('=' * 62, flush=True)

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
    # Debug also turns on the reloader, which restarts the server whenever
    # a .py file changes and would kill every running extraction - so it
    # stays off unless DEBUG=true is set explicitly.
    default_debug = 'false'
    debug = env.get('DEBUG', default_debug).lower() == 'true'

    app = create_app()
    data_folder = app.extensions['frame_extractor'].settings.data_folder

    # Wait only briefly for the probed engine; the probe itself keeps
    # running on a background thread and the UI shows the final result.
    from app.services import accel as accel_svc
    accel_info = accel_svc.wait_for_info(timeout=3)

    display_host = '127.0.0.1' if host in ('0.0.0.0', '') else host
    url = f'http://{display_host}:{port}'

    print('=' * 62)
    print('  视频帧提取器  Video Frame Extractor')
    print(f'  访问地址 : {url}   （浏览器未自动打开时请手动访问）')
    print(f'  数据目录 : {data_folder}')
    if accel_info.get('ready'):
        print(f"  加速引擎 : {accel_info.get('headline')}")
        if accel_info.get('detail'):
            print(f"            {accel_info.get('detail')}")
    else:
        print('  加速引擎 : 检测中…（打开页面后可在状态栏查看最终结果）')
    if port != preferred:
        print(f'  提示     : 端口 {preferred} 被占用，已自动改用 {port}')
    print('  退出     : 在本窗口按 Ctrl+C，或直接关闭窗口')
    print('=' * 62, flush=True)

    open_browser = env.get('OPEN_BROWSER', '1' if IS_FROZEN else '0') != '0'
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()

    try:
        app.run(host=host, port=port, debug=debug, threaded=True,
                use_reloader=debug)
    except KeyboardInterrupt:
        pass
    print('\n服务已停止，再见。')


if __name__ == '__main__':
    main()
