"""Run Windows Tk GUI cases in fresh interpreters to avoid Tcl teardown conflicts."""
import subprocess
import sys

def main():
    base=[sys.executable,"-m","pytest","-q"]
    gui=["test_marketplace_windows_ui","test_preview_layout_and_theme_windows","test_first_run_find_flow_windows"]
    if sys.platform!="win32":
        return subprocess.call(base)
    commands=[base+["-k","not ("+" or ".join(gui)+")"]]
    commands.extend(base+["-k",name] for name in gui)
    for command in commands:
        print("Running:", " ".join(command),flush=True)
        result=subprocess.call(command)
        if result: return result
    return 0

if __name__=="__main__":
    raise SystemExit(main())
