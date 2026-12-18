import requests
import os
import zipfile
import shutil
import io
import re
import tkinter as tk
from tkinter import messagebox
import subprocess
import sys
import tempfile
import time


class AutoUpdater:
    """GitHub auto-updater for Autofishing_Playtogether application."""

    def __init__(self, repo_url="https://github.com/john-nguyen09/Autofishing_Playtogether", current_version=None):
        self.repo_url = repo_url
        self.api_url = repo_url.replace(
            "github.com", "api.github.com/repos") + "/releases/latest"
        self.current_version = current_version or self._get_current_version()
        self.temp_dir = None
        self.extracted_path = None

    def _get_current_version(self):
        """Try to get the current version from version.py or default to 0.0.0"""
        try:
            # First try to import version from version.py
            try:
                from version import version
                return version
            except ImportError:
                return '0.0.0'
        except:
            pass
        return "0.0.0"

    @staticmethod
    def _find_app_asset(release):
        """Return the download URL of the built AutofishingApp-*.zip asset."""
        for asset in release.get("assets", []):
            name = asset.get("name", "")
            if name.startswith("AutofishingApp") and name.endswith(".zip"):
                return asset["browser_download_url"]
        return None

    def check_for_updates(self):
        """Check if a newer version is available on GitHub"""
        # Updates replace the built exe; running from source is updated with git.
        if not getattr(sys, 'frozen', False):
            return {"available": False}
        try:
            response = requests.get(self.api_url, timeout=5)
            if response.status_code == 200:
                latest_release = response.json()
                latest_version = latest_release["tag_name"].lstrip("v")
                download_url = self._find_app_asset(latest_release)

                # Compare versions
                if download_url and self._is_newer_version(latest_version, self.current_version):
                    return {
                        "available": True,
                        "current_version": self.current_version,
                        "latest_version": latest_version,
                        "release_notes": latest_release.get("body", ""),
                        "download_url": download_url,
                        "release_date": latest_release["published_at"]
                    }

            return {"available": False}
        except Exception as e:
            print(f"Error checking for updates: {str(e)}")
            return {"available": False, "error": str(e)}

    def _is_newer_version(self, latest, current):
        """Compare two semantic version strings"""
        def normalize(v):
            # Convert to list of integers for easy comparison
            return [int(x) for x in re.sub(r'[^0-9.]', '', v).split('.')]

        try:
            latest_parts = normalize(latest)
            current_parts = normalize(current)

            # Pad with zeros to make same length
            while len(latest_parts) < len(current_parts):
                latest_parts.append(0)
            while len(current_parts) < len(latest_parts):
                current_parts.append(0)

            # Compare each component
            for i in range(len(latest_parts)):
                if latest_parts[i] > current_parts[i]:
                    return True
                elif latest_parts[i] < current_parts[i]:
                    return False

            return False  # Equal versions
        except:
            # If comparison fails, assume newer version is available
            return True

    def download_update(self, download_url, progress_callback=None):
        """Download the latest version but don't install yet"""
        try:
            # Download the update
            if progress_callback:
                progress_callback(0, "Downloading update...")

            response = requests.get(download_url, stream=True, timeout=30)
            response.raise_for_status()

            # Create a temporary directory
            self.temp_dir = tempfile.mkdtemp()
            zip_path = os.path.join(self.temp_dir, "AutoFishingUpdate.zip")

            # Save the zip file
            with open(zip_path, 'wb') as f:
                total_length = response.headers.get('content-length')

                if total_length is None:  # No content length header
                    f.write(response.content)
                else:
                    dl = 0
                    total_length = int(total_length)
                    for data in response.iter_content(chunk_size=4096):
                        dl += len(data)
                        f.write(data)
                        if progress_callback:
                            progress_callback(
                                int(dl / total_length * 50), "Downloading update...")

            if progress_callback:
                progress_callback(50, "Extracting files...")

            # Extract the zip file
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                extract_dir = os.path.join(
                    self.temp_dir, "AutoFishingExtracted")
                zip_ref.extractall(extract_dir)

                # The release zip holds the app files at its root; tolerate a
                # single wrapping folder too.
                entries = os.listdir(extract_dir)
                if len(entries) == 1 and os.path.isdir(os.path.join(extract_dir, entries[0])):
                    self.extracted_path = os.path.join(extract_dir, entries[0])
                else:
                    self.extracted_path = extract_dir
                exe_name = os.path.basename(sys.executable)
                if not os.path.isfile(os.path.join(self.extracted_path, exe_name)):
                    raise RuntimeError(
                        f"{exe_name} not found in the downloaded update")

                if progress_callback:
                    progress_callback(75, "Update ready to install...")

                return True
        except Exception as e:
            print(f"Error during update download: {str(e)}")
            if progress_callback:
                progress_callback(0, f"Error: {str(e)}")
            return False

    def _create_updater_script(self):
        """Write a PowerShell script that installs the update once the app exits.

        The app is a PyInstaller exe, so there is no Python to run a .py
        helper with: sys.executable is the app itself.
        """
        app_path = os.path.abspath(sys.executable)
        app_dir = os.path.dirname(app_path)
        log_path = os.path.join(tempfile.gettempdir(), "AutofishingUpdate.log")
        script_path = os.path.join(self.temp_dir, "finish_update.ps1")

        def ps(value):
            return "'" + value.replace("'", "''") + "'"

        script = f"""$ErrorActionPreference = 'Continue'
$appPath = {ps(app_path)}
$appDir = {ps(app_dir)}
$source = {ps(self.extracted_path)}
$tempDir = {ps(self.temp_dir)}
Start-Transcript -Path {ps(log_path)} -Force | Out-Null

# Wait for the app and its fishing worker processes (same exe) to exit.
$deadline = (Get-Date).AddSeconds(60)
while ((Get-Date) -lt $deadline) {{
    $running = Get-Process -ErrorAction SilentlyContinue |
        Where-Object {{ $_.Path -eq $appPath }}
    if (-not $running) {{ break }}
    Start-Sleep -Milliseconds 500
}}
Get-Process -ErrorAction SilentlyContinue |
    Where-Object {{ $_.Path -eq $appPath }} |
    Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

# Copy the new files over the install; files only the user has are kept.
robocopy $source $appDir /E /R:10 /W:1 /NP
$code = $LASTEXITCODE
Write-Output "robocopy exit code: $code"

Start-Process -FilePath $appPath -WorkingDirectory $appDir
Stop-Transcript | Out-Null
if ($code -lt 8) {{
    Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
}}
"""
        with open(script_path, 'w', encoding='utf-8-sig') as f:
            f.write(script)
        return script_path

    def prompt_for_update(self, parent=None, update_info=None):
        """Shows a dialog asking if the user wants to update"""
        if update_info is None:
            update_info = self.check_for_updates()

        if not update_info.get("available", False):
            return False

        # Create a custom dialog
        dialog = tk.Toplevel(parent) if parent else tk.Tk()
        dialog.title("Update Available")
        dialog.geometry("400x500")

        # Make dialog modal
        dialog.grab_set()
        dialog.transient(parent) if parent else None

        # Add content
        frame = tk.Frame(dialog, padx=20, pady=20)
        frame.pack(fill=tk.BOTH, expand=True)

        tk.Label(frame, text="A new version is available!",
                 font=("", 12, "bold")).pack(anchor=tk.W)
        tk.Label(frame, text=f"Current version: {update_info['current_version']}").pack(
            anchor=tk.W, pady=(10, 0))
        tk.Label(frame, text=f"Latest version: {update_info['latest_version']}").pack(
            anchor=tk.W)

        # Release notes
        if update_info.get("release_notes"):
            tk.Label(frame, text="Release Notes:", font=(
                "", 10, "bold")).pack(anchor=tk.W, pady=(10, 0))
            notes_frame = tk.Frame(frame)
            notes_frame.pack(fill=tk.BOTH, expand=True, pady=5)

            notes_text = tk.Text(notes_frame, wrap=tk.WORD, height=8, width=40)
            notes_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            notes_text.insert(tk.END, update_info["release_notes"])
            notes_text.config(state=tk.DISABLED)

            scrollbar = tk.Scrollbar(notes_frame, command=notes_text.yview)
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            notes_text.config(yscrollcommand=scrollbar.set)

        # Buttons
        button_frame = tk.Frame(frame)
        button_frame.pack(fill=tk.X, pady=(15, 0))

        update_choice = [False]  # Use a list to store the result

        def on_update():
            update_choice[0] = True
            dialog.destroy()

        def on_skip():
            dialog.destroy()

        tk.Button(button_frame, text="Update Now", command=on_update,
                  width=15).pack(side=tk.RIGHT, padx=5)
        tk.Button(button_frame, text="Skip", command=on_skip,
                  width=15).pack(side=tk.RIGHT)

        # Center the dialog
        if parent:
            dialog.geometry(
                f"+{parent.winfo_rootx() + 50}+{parent.winfo_rooty() + 50}")
        else:
            dialog.eval('tk::PlaceWindow . center')

        # Wait for the dialog to close
        dialog.wait_window()

        return update_choice[0]

    def show_progress_dialog(self, parent=None):
        """Shows a progress dialog for the update"""
        dialog = tk.Toplevel(parent) if parent else tk.Tk()
        dialog.title("Updating Application")
        dialog.geometry("350x120")
        dialog.resizable(False, False)

        # Make dialog modal
        dialog.grab_set()
        dialog.transient(parent) if parent else None

        # Add content
        frame = tk.Frame(dialog, padx=20, pady=20)
        frame.pack(fill=tk.BOTH, expand=True)

        status_label = tk.Label(frame, text="Preparing to update...")
        status_label.pack(fill=tk.X, pady=(0, 10))

        progress = tk.IntVar()
        progress_bar = tk.ttk.Progressbar(
            frame, variable=progress, maximum=100)
        progress_bar.pack(fill=tk.X)

        # Center the dialog
        if parent:
            dialog.geometry(
                f"+{parent.winfo_rootx() + 50}+{parent.winfo_rooty() + 50}")
        else:
            dialog.eval('tk::PlaceWindow . center')

        # Update function. This is called from the background download
        # thread, so the actual widget updates are marshaled onto the main
        # thread via dialog.after() - Tkinter widgets are not thread-safe.
        def update_progress(percent, message):
            def apply():
                progress.set(percent)
                status_label.config(text=message)
                if percent >= 100:
                    # Wait a bit before closing
                    dialog.after(1000, dialog.destroy)

            dialog.after(0, apply)

        return dialog, update_progress

    def update_if_available(self, parent=None, update_info=None):
        """Check for updates and install if available and approved by user"""
        if update_info is None:
            update_info = self.check_for_updates()

        if not update_info.get("available", False):
            return False

        if not self.prompt_for_update(parent, update_info=update_info):
            return False

        # Show progress dialog
        progress_dialog, progress_callback = self.show_progress_dialog(
            parent)

        # do_update runs on a background thread so the download doesn't
        # block the UI. Any Tkinter calls it needs (messagebox, destroying
        # the dialog) are marshaled onto the main thread via parent.after(),
        # since Tkinter widgets are not thread-safe.
        def do_update():
            success = self.download_update(
                update_info["download_url"],
                progress_callback
            )

            def finish_success():
                # Create the updater script
                updater_script = self._create_updater_script()

                messagebox.showinfo(
                    "Update Ready",
                    "The update has been downloaded and will be installed when the application restarts. "
                    "The application will now close and restart automatically."
                )

                # Launch the updater script
                self.launch_updater_and_exit(updater_script)

            def finish_failure():
                progress_dialog.destroy()
                messagebox.showerror(
                    "Update Failed",
                    "There was an error downloading the update. "
                    "Please try again later."
                )

            if success:
                progress_callback(90, "Update ready to install...")
                time.sleep(1)
                progress_callback(100, "Finishing update...")
            finish = finish_success if success else finish_failure

            if parent:
                parent.after(0, finish)
            else:
                finish()

        # Run update in a separate thread to not block the UI
        import threading
        update_thread = threading.Thread(target=do_update)
        update_thread.daemon = True
        update_thread.start()

        return True

    def launch_updater_and_exit(self, updater_script):
        """Launch the updater script and exit the current application"""
        try:
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-WindowStyle", "Hidden", "-File", updater_script],
                creationflags=(subprocess.CREATE_NO_WINDOW
                               | subprocess.CREATE_NEW_PROCESS_GROUP),
                close_fds=True,
            )
            # Exit this application so its files can be replaced
            os._exit(0)
        except Exception as e:
            print(f"Error launching updater: {str(e)}")
            messagebox.showerror(
                "Update Error",
                f"Failed to launch updater: {str(e)}"
            )


if __name__ == "__main__":
    # Test the updater
    updater = AutoUpdater()
    root = tk.Tk()
    root.withdraw()  # Hide the root window

    if updater.update_if_available(root):
        print("Update process started")
    else:
        print("No update needed or user skipped")
        root.destroy()
