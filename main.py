import argparse, json, sys
from pathlib import Path

# Handle isolated archive worker subprocess BEFORE importing GUI/tkinter or app_logging.
if len(sys.argv) >= 2 and sys.argv[1] == '--archive-worker':
    from archive_service._la_worker import main as _archive_worker_main
    raise SystemExit(_archive_worker_main(sys.argv[2:]))

if sys.platform == 'win32':
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    try:
        import ctypes, app_info
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_info.MACOS_BUNDLE_ID or app_info.APP_ID)
    except Exception:
        pass

from epub_metadata import APP_NAME, APP_VERSION, EpubError, configure_paths


def main():
    ap = argparse.ArgumentParser(prog=APP_NAME, description=f'{APP_NAME} v{APP_VERSION}')
    ap.add_argument('--portable', action='store_true', help='Store configuration and cache in a local data/ folder beside the app.')
    ap.add_argument('--config-dir', default=None, help='Explicit configuration directory override (for testing/isolation).')
    ap.add_argument('--version', action='store_true', help='Print application name and version and exit.')
    ap.add_argument(
        '--version-out', default=None, metavar='PATH',
        help='Optional path to write version text (useful for console-less Windows executables).',
    )
    ap.add_argument('--gui-smoke-test', action='store_true', help='Run non-interactive GUI/cover/dialog smoke test and exit.')
    ap.add_argument(
        '--diagnostics-out', default=None, metavar='PATH',
        help='Optional path to write redacted diagnostics during --gui-smoke-test.',
    )
    ap.add_argument(
        '--verify-https', nargs='?', const='default', default=None, metavar='URL',
        help='Explicitly test HTTPS TLS verification against a public endpoint (no credentials) and exit.',
    )
    ap.add_argument(
        '--verify-https-out', default=None, metavar='PATH',
        help='Optional path to write structured JSON result from --verify-https.',
    )
    ap.add_argument('files', nargs='*', help='Optional EPUB or PDF files/folders to load on startup.')
    args, _ = ap.parse_known_args()
    if args.version:
        ver_text = f'{APP_NAME} {APP_VERSION}'
        if args.version_out:
            out_p = Path(args.version_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(ver_text + '\n', encoding='utf-8')
        print(ver_text)
        sys.exit(0)
    try:
        configure_paths(portable=(True if args.portable else None), config_dir_override=args.config_dir)
    except EpubError as e:
        try:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk(); r.withdraw()
            messagebox.showerror(f'{APP_NAME} — Portable Mode Error', str(e))
            r.destroy()
        except Exception:
            print(f'Error: {e}', file=sys.stderr)
        sys.exit(1)
    import app_info
    from app_logging import get_logger, setup_logging
    from epub_metadata import active_config_mode
    setup_logging()
    mode_label, _ = active_config_mode()
    exec_mode = 'frozen' if getattr(sys, 'frozen', False) else 'source'
    osi = app_info.get_os_info()
    get_logger('app').info(
        'Starting %s v%s (%s, config=%s, os=%s, python=%s)',
        APP_NAME, APP_VERSION, exec_mode, mode_label, osi.get('summary', sys.platform), osi.get('python', ''),
    )
    if args.verify_https is not None:
        import net_tls
        target = net_tls.DEFAULT_VERIFY_URL if args.verify_https == 'default' else str(args.verify_https)
        res = net_tls.verify_public_https_endpoint(target)
        if args.verify_https_out:
            out_p = Path(args.verify_https_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(res, indent=2) + '\n', encoding='utf-8')
        print(
            f'HTTPS verify: backend={res["backend"]} tls_ok={res["tls_ok"]} '
            f'endpoint_ok={res["endpoint_ok"]} http_status={res["http_status"]} detail={res["detail"]}'
        )
        sys.exit(0 if res['tls_ok'] else 1)
    if args.gui_smoke_test:
        from gui import run_gui_smoke_test
        try:
            run_gui_smoke_test(initial_files=args.files, diagnostics_out=args.diagnostics_out)
        except Exception as exc:
            print(f'GUI smoke test FAILED: {exc}', file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
    from gui import main as gui_main
    gui_main(initial_files=args.files)


if __name__ == '__main__':
    main()
