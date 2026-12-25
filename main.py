import argparse, sys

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
    ap.add_argument('--version', action='version', version=f'{APP_NAME} {APP_VERSION}')
    ap.add_argument('--gui-smoke-test', action='store_true', help='Run non-interactive GUI/cover/dialog smoke test and exit.')
    ap.add_argument('files', nargs='*', help='Optional EPUB or PDF files/folders to load on startup.')
    args, _ = ap.parse_known_args()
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
    from app_logging import setup_logging
    setup_logging()
    if args.gui_smoke_test:
        from gui import run_gui_smoke_test
        try:
            run_gui_smoke_test(initial_files=args.files)
        except Exception as exc:
            print(f'GUI smoke test FAILED: {exc}', file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
    from gui import main as gui_main
    gui_main(initial_files=args.files)


if __name__ == '__main__':
    main()
