# DevOps Dashboard

A desktop control panel for the DevOps CI/CD project. It starts and stops every part of the setup, shows live status, and runs the demo actions in one click, instead of typing the commands by hand.

![Overview](screenshot-overview.png)

## Run it

```bash
chmod +x DevOps_Dashboard-1.0.0-x86_64.AppImage
./DevOps_Dashboard-1.0.0-x86_64.AppImage
```

It runs on any x86-64 Linux with glibc 2.28 or newer (Fedora, Ubuntu 20.04+, Debian 10+, Arch, openSUSE…), on both Wayland and X11. If your system has no FUSE, start it with `--appimage-extract-and-run`.

**Requirements on the host:** `vagrant` (with `vagrant-libvirt`), `ssh` and `git`, which you already use for this project. Nothing has to be installed in the VM.

## Pages

| Page | What it does |
| --- | --- |
| **Overview** | Status cards for the VM, Minikube, Jenkins, SonarQube, the application, Prometheus, Grafana and the port-forwards, each with Start / Stop / Open. **Start everything** runs the whole start-up routine in order; **Stop everything** shuts it all down. The bottom strip shows the latest Jenkins build. |
| **Demo** | Test the API (POST + GET through nginx → Spring → MySQL), traffic generator for Grafana, scaling, self-healing, rolling restart, push a demo change, trigger a Jenkins build, and quick links. |
| **Pods** | Live pod table for `devops`, `monitoring` or all namespaces, plus the backend autoscaler status. |
| **Settings** | Folders, VM IP, Minikube flags, Jenkins job, user and API token, refresh interval. Saved to `~/.config/devops-dashboard/config.json`. |

The **Activity** panel at the bottom streams the output of every command. A running task can be cancelled from the bottom bar.

## How it works

- **Status** is checked every 8 seconds: an HTTP probe to each web service (`192.168.56.10:8080`, `:9000`, `:8081`, `:3000`, `:9090`) and one SSH call into the VM that reads Minikube, Jenkins, SonarQube, port-forward and pod state.
- **VM commands** go over SSH with Vagrant's own key (from `vagrant ssh-config`). One connection is reused, so checks take well under a second. If that fails, it falls back to `vagrant ssh -c`.
- **Port-forwards** are started with `setsid nohup kubectl port-forward …` in the VM. With *Reconnect port-forwards automatically* on (the default), the dashboard restarts them when a deploy replaces the pods they pointed at.

## Showing Jenkins builds

Jenkins needs an API token for the build strip and the **Run build** button:

1. In Jenkins, click your name (top right) → **Security** → **API Token** → **Add new token** → **Generate**, and copy it.
2. In the dashboard, open **Settings**, fill in **Jenkins user** and **Jenkins API token**, and click **Save**.

## Build the AppImage yourself

```bash
pip install uv            # provides a portable Python
./build-appimage.sh       # creates DevOps_Dashboard-1.0.0-x86_64.AppImage
```

The script bundles Python 3.12 and PySide6 6.7 (Qt), removes unused Qt modules, and packs the result with `appimagetool`. `vendor/libxcb-cursor.so.0` is a fallback used only on systems that don't have that library.

To run from source instead: `pip install PySide6-Essentials` and then `python3 devops_dashboard.py`. Add `--preview` to see the interface with sample data.
