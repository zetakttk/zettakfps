#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZettaK Monitor 1.0 - Overlay de FPS, Temperaturas (CPU/GPU) y Consumo (W)
Diseñado para Windows 10 Pro (PCs de gama baja / Intel Core 4ta gen / AMD / NVIDIA).

Seguridad anti-cheat:
- NO inyecta DLLs dentro del juego (seguro para Fortnite, Valorant, CS2, etc.).
- Lee sensores reales desde:
  * LibreHardwareMonitor / OpenHardwareMonitor (WMI: CPU Temp, CPU W, GPU Temp, GPU W).
  * nvidia-smi (si tienes GPU NVIDIA: GPU Temp, GPU Load %, GPU W).
  * Windows WMI / ACPI (CPU %, RAM, zona termica ACPI cuando este disponible).
  * RivaTuner Statistics Server / PresentMon (si quieres FPS reales en overlay externo).
"""

from __future__ import annotations

import csv
import ctypes
import datetime
import mmap
import os
import queue
import struct
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any

IS_WINDOWS = os.name == "nt"

APP_NAME = "zettak_monitor1.0"
APP_TITLE = "ZettaK Monitor 1.0  |  FPS · Temps · Consumo"

if getattr(sys, "frozen", False):
    SCRIPT_DIR = Path(sys.executable).resolve().parent
else:
    SCRIPT_DIR = Path(__file__).resolve().parent

# Paleta oscura gaming
BG_ROOT = "#090D16"
BG_CARD = "#101726"
BG_CARD_ALT = "#172136"
BG_OVERLAY = "#0B1120"
BORDER = "#24324D"
ACCENT = "#10B981"
CYAN = "#22D3EE"
AMBER = "#F59E0B"
RED = "#EF4444"
TEXT_MAIN = "#F1F5F9"
TEXT_MUTED = "#94A3B8"
TEXT_DARK = "#051B14"


def run_cmd(args: list[str], timeout: int = 10) -> subprocess.CompletedProcess[str]:
    flags = 0x08000000 if IS_WINDOWS else 0
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        creationflags=flags,
    )


def run_ps(command: str, timeout: int = 12) -> subprocess.CompletedProcess[str]:
    return run_cmd(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        timeout=timeout,
    )


# ------------------------------------------------------------------------------
# LECTURA REAL DE SENSORES (SIN DATOS FALSOS)
# ------------------------------------------------------------------------------
def read_rtss_fps() -> float | None:
    """Intenta leer FPS reales desde la memoria compartida de RivaTuner (RTSS)."""
    if not IS_WINDOWS:
        return None
    try:
        shm = mmap.mmap(-1, 4096, tagname="RTSSSharedMemoryV2", access=mmap.ACCESS_READ)
        raw = shm.read(4096)
        shm.close()
        sig, ver, app_entry_size, app_arr_offset, app_arr_size = struct.unpack_from("<IIIII", raw, 0)
        if sig != 0x52545353 or app_arr_size == 0:
            return None
        best_fps = 0.0
        for i in range(min(app_arr_size, 16)):
            off = app_arr_offset + i * app_entry_size
            if off + 320 > len(raw):
                break
            pid = struct.unpack_from("<I", raw, off)[0]
            if pid == 0:
                continue
            # Offset aproximado de dwFrames / time en RTSSSharedMemoryV2
            if off + 280 <= len(raw):
                frames = struct.unpack_from("<I", raw, off + 272)[0]
                t0, t1 = struct.unpack_from("<II", raw, off + 264)
                dt = t1 - t0
                if frames > 0 and dt > 0:
                    fps = (frames * 1000.0) / dt
                    if 1.0 <= fps <= 1000.0 and fps > best_fps:
                        best_fps = fps
        return round(best_fps, 1) if best_fps > 0 else None
    except Exception:
        return None


def read_nvidia_smi() -> dict[str, Any]:
    """Lee GPU Temp, GPU Load % y Power (W) si hay GPU NVIDIA con nvidia-smi."""
    if not IS_WINDOWS:
        return {}
    try:
        res = run_cmd(
            [
                "nvidia-smi",
                "--query-gpu=name,temperature.gpu,utilization.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            timeout=5,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return {}
        parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
        if len(parts) < 4:
            return {}
        out: dict[str, Any] = {"gpu_name": parts[0], "source": "nvidia-smi"}
        try:
            out["gpu_temp"] = float(parts[1])
        except ValueError:
            pass
        try:
            out["gpu_load"] = float(parts[2])
        except ValueError:
            pass
        try:
            out["gpu_watts"] = float(parts[3])
        except ValueError:
            pass
        return out
    except Exception:
        return {}


def read_wmi_sensors() -> dict[str, Any]:
    """Lee CPU %, RAM y sensores de LibreHardwareMonitor / OpenHardwareMonitor / ACPI."""
    if not IS_WINDOWS:
        return {
            "cpu_load": 32.0,
            "cpu_temp": 58.0,
            "cpu_watts": 38.5,
            "gpu_load": 74.0,
            "gpu_temp": 63.0,
            "gpu_watts": 42.0,
            "ram_pct": 61.0,
            "ram_txt": "4.9 / 8.0 GB",
            "gpu_name": "Vista previa (simulado)",
            "source": "Modo vista previa (no Windows)",
        }

    ps = r"""
    $out = @{}
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue
    $cpu = Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cpu) {
        $out.cpu_load = if ($null -ne $cpu.LoadPercentage) { [double]$cpu.LoadPercentage } else { -1 }
        $out.cpu_name = $cpu.Name.Trim()
    }
    if ($os) {
        $rt = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
        $rf = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
        $ru = [math]::Round($rt - $rf, 1)
        $out.ram_pct = if ($rt -gt 0) { [math]::Round(($ru / $rt) * 100, 1) } else { 0 }
        $out.ram_txt = "$ru / $rt GB"
    }

    $foundLHM = $false
    foreach ($ns in @("root\LibreHardwareMonitor", "root\OpenHardwareMonitor")) {
        $sensors = Get-CimInstance -Namespace $ns -ClassName Sensor -ErrorAction SilentlyContinue
        if ($sensors) {
            $foundLHM = $true
            $out.sensor_ns = $ns
            foreach ($s in $sensors) {
                $n = $s.Name.ToLower()
                if ($s.SensorType -eq "Temperature") {
                    if ($null -eq $out.cpu_temp -and ($n -match "cpu package|core average|cpu core|core #1")) {
                        $out.cpu_temp = [math]::Round([double]$s.Value, 1)
                    }
                    if ($null -eq $out.gpu_temp -and ($n -match "gpu core|gpu")) {
                        $out.gpu_temp = [math]::Round([double]$s.Value, 1)
                    }
                }
                if ($s.SensorType -eq "Power") {
                    if ($null -eq $out.cpu_watts -and ($n -match "cpu package|package")) {
                        $out.cpu_watts = [math]::Round([double]$s.Value, 1)
                    }
                    if ($null -eq $out.gpu_watts -and ($n -match "gpu package|gpu power|gpu")) {
                        $out.gpu_watts = [math]::Round([double]$s.Value, 1)
                    }
                }
                if ($s.SensorType -eq "Load" -and $null -eq $out.gpu_load -and $n -match "gpu core") {
                    $out.gpu_load = [math]::Round([double]$s.Value, 1)
                }
            }
            break
        }
    }

    if (-not $foundLHM -or $null -eq $out.cpu_temp) {
        $tz = Get-CimInstance -Namespace "root\wmi" -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($tz -and $tz.CurrentTemperature -gt 2000) {
            $c = [math]::Round(($tz.CurrentTemperature / 10.0) - 273.15, 1)
            if ($c -gt 0 -and $c -lt 120) {
                $out.cpu_temp = $c
                $out.cpu_temp_src = "ACPI"
            }
        }
    }

    $out | ConvertTo-Json -Compress
    """
    res = run_ps(ps, timeout=12)
    if res.returncode != 0 or not res.stdout.strip():
        return {"source": "Sin lectura WMI"}

    import json
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
        data["source"] = data.get("sensor_ns") or (data.get("cpu_temp_src") or "Windows WMI")
        return data
    except Exception:
        return {"source": "Error parseando sensores"}


# ------------------------------------------------------------------------------
# OVERLAY FLOTANTE TRANSPARENTE (ARRASTRABLE)
# ------------------------------------------------------------------------------
class CompactOverlay(tk.Toplevel):
    def __init__(self, master: tk.Tk, on_expand: Any) -> None:
        super().__init__(master)
        self.on_expand = on_expand
        self._drag_x = 0
        self._drag_y = 0

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 0.86)
        except tk.TclError:
            pass
        self.configure(bg=BG_OVERLAY, highlightthickness=1, highlightbackground=ACCENT)
        self.geometry("+18+18")

        self.bind("<ButtonPress-1>", self._start_drag)
        self.bind("<B1-Motion>", self._on_drag)

        wrap = tk.Frame(self, bg=BG_OVERLAY, padx=10, pady=6)
        wrap.pack()
        wrap.bind("<ButtonPress-1>", self._start_drag)
        wrap.bind("<B1-Motion>", self._on_drag)

        self.lbl_fps = tk.Label(wrap, text="FPS: --", font=("Consolas", 11, "bold"), fg=ACCENT, bg=BG_OVERLAY)
        self.lbl_fps.grid(row=0, column=0, sticky="w", padx=(0, 12))

        self.lbl_cpu = tk.Label(wrap, text="CPU: --%  --°C  --W", font=("Consolas", 10, "bold"), fg=CYAN, bg=BG_OVERLAY)
        self.lbl_cpu.grid(row=1, column=0, sticky="w")

        self.lbl_gpu = tk.Label(wrap, text="GPU: --%  --°C  --W", font=("Consolas", 10, "bold"), fg=AMBER, bg=BG_OVERLAY)
        self.lbl_gpu.grid(row=2, column=0, sticky="w")

        self.lbl_pwr = tk.Label(wrap, text="TOTAL: -- W  |  RAM: --%", font=("Consolas", 9), fg=TEXT_MUTED, bg=BG_OVERLAY)
        self.lbl_pwr.grid(row=3, column=0, sticky="w", pady=(2, 0))

        btn_back = tk.Button(
            wrap,
            text="Panel",
            command=self.on_expand,
            bg=BG_CARD_ALT,
            fg=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 7, "bold"),
            padx=6,
            pady=1,
            cursor="hand2",
            bd=0,
        )
        btn_back.grid(row=0, column=1, sticky="e")

        for w in (self.lbl_fps, self.lbl_cpu, self.lbl_gpu, self.lbl_pwr):
            w.bind("<ButtonPress-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)

    def _start_drag(self, e: tk.Event) -> None:
        self._drag_x = e.x
        self._drag_y = e.y

    def _on_drag(self, e: tk.Event) -> None:
        x = self.winfo_x() + (e.x - self._drag_x)
        y = self.winfo_y() + (e.y - self._drag_y)
        self.geometry(f"+{x}+{y}")

    def update_data(self, d: dict[str, Any]) -> None:
        fps_txt = f"{d['fps']:.0f}" if d.get("fps") is not None else "N/D"
        ct = f"{d['cpu_temp']:.0f}°C" if d.get("cpu_temp") is not None else "--°C"
        cl = f"{d['cpu_load']:.0f}%" if d.get("cpu_load") is not None else "--%"
        cw = f"{d['cpu_watts']:.0f}W" if d.get("cpu_watts") is not None else "--W"

        gt = f"{d['gpu_temp']:.0f}°C" if d.get("gpu_temp") is not None else "--°C"
        gl = f"{d['gpu_load']:.0f}%" if d.get("gpu_load") is not None else "--%"
        gw = f"{d['gpu_watts']:.0f}W" if d.get("gpu_watts") is not None else "--W"

        tot_w = d.get("total_watts")
        tot_txt = f"{tot_w:.0f} W" if tot_w is not None else "-- W"
        ram_p = f"{d['ram_pct']:.0f}%" if d.get("ram_pct") is not None else "--%"

        self.lbl_fps.configure(text=f"FPS: {fps_txt}")
        self.lbl_cpu.configure(text=f"CPU: {cl}  {ct}  {cw}")
        self.lbl_gpu.configure(text=f"GPU: {gl}  {gt}  {gw}")
        self.lbl_pwr.configure(text=f"TOTAL: {tot_txt}  |  RAM: {ram_p}")


# ------------------------------------------------------------------------------
# APLICACION PRINCIPAL
# ------------------------------------------------------------------------------
class ZettaKMonitorApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("760x500")
        self.minsize(680, 440)
        self.configure(bg=BG_ROOT)

        self.ui_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self.running = True
        self.logging_csv = False
        self.csv_path: Path | None = None
        self.overlay: CompactOverlay | None = None

        self.var_base_tdp = tk.DoubleVar(value=35.0)  # Placa/RAM/ventiladores/disco aprox.
        self.var_alpha = tk.DoubleVar(value=0.86)

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<F8>", lambda _e: self._toggle_overlay())

        self.after(150, self._drain_queue)
        self.after(300, self._poll_loop)

    def _build_ui(self) -> None:
        # Header
        h = tk.Frame(self, bg=BG_CARD, height=62, highlightthickness=1, highlightbackground=BORDER)
        h.pack(fill="x")
        h.pack_propagate(False)

        left = tk.Frame(h, bg=BG_CARD)
        left.pack(side="left", padx=20)
        tk.Label(left, text="ZETTAK", font=("Segoe UI", 17, "bold"), fg=ACCENT, bg=BG_CARD).pack(side="left")
        tk.Label(left, text=" MONITOR 1.0", font=("Segoe UI", 17, "bold"), fg=TEXT_MAIN, bg=BG_CARD).pack(side="left")

        tk.Button(
            h,
            text="Overlay Flotante (F8)",
            command=self._toggle_overlay,
            bg=ACCENT,
            fg=TEXT_DARK,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=14,
            pady=7,
            cursor="hand2",
            bd=0,
        ).pack(side="right", padx=18)

        # Tarjetas principales
        grid = tk.Frame(self, bg=BG_ROOT)
        grid.pack(fill="x", padx=16, pady=(14, 8))

        self.v_fps, self.s_fps = self._card(grid, 0, 0, "FPS (JUEGO)", ACCENT)
        self.v_cpu, self.s_cpu = self._card(grid, 0, 1, "CPU (TEMP / USO)", CYAN)
        self.v_gpu, self.s_gpu = self._card(grid, 1, 0, "GPU (TEMP / USO)", AMBER)
        self.v_pwr, self.s_pwr = self._card(grid, 1, 1, "CONSUMO ENERGÉTICO", "#F472B6")

        # Barra de control y registro CSV
        ctrl = tk.Frame(self, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER, padx=16, pady=12)
        ctrl.pack(fill="x", padx=16, pady=6)

        self.lbl_source = tk.Label(
            ctrl,
            text="Fuente de sensores: detectando...",
            font=("Segoe UI", 9, "bold"),
            fg=CYAN,
            bg=BG_CARD,
        )
        self.lbl_source.pack(anchor="w")

        self.lbl_hint = tk.Label(
            ctrl,
            text=(
                "Tip: Para leer temperaturas/W exactos de CPU Intel/AMD abre LibreHardwareMonitor en segundo plano; "
                "para FPS en juegos sin riesgo anti-cheat, abre RivaTuner (MSI Afterburner)."
            ),
            font=("Segoe UI", 8),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            wraplength=690,
            justify="left",
        )
        self.lbl_hint.pack(anchor="w", pady=(3, 10))

        row = tk.Frame(ctrl, bg=BG_CARD)
        row.pack(fill="x")

        self.btn_csv = tk.Button(
            row,
            text="●  Grabar sesión a CSV",
            command=self._toggle_csv,
            bg=BG_CARD_ALT,
            fg=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=6,
            cursor="hand2",
            bd=0,
        )
        self.btn_csv.pack(side="left")

        tk.Label(row, text="   Consumo base PC (W):", font=("Segoe UI", 8), fg=TEXT_MUTED, bg=BG_CARD).pack(side="left")
        tk.Spinbox(
            row,
            from_=15,
            to=120,
            textvariable=self.var_base_tdp,
            width=5,
            bg=BG_CARD_ALT,
            fg=TEXT_MAIN,
            buttonbackground=BG_CARD_ALT,
            relief="flat",
        ).pack(side="left", padx=6)

        tk.Label(row, text="   Opacidad Overlay:", font=("Segoe UI", 8), fg=TEXT_MUTED, bg=BG_CARD).pack(side="left")
        tk.Scale(
            row,
            from_=0.45,
            to=1.0,
            resolution=0.05,
            orient="horizontal",
            variable=self.var_alpha,
            command=self._update_alpha,
            bg=BG_CARD,
            fg=TEXT_MAIN,
            troughcolor=BG_CARD_ALT,
            highlightthickness=0,
            length=110,
            showvalue=False,
        ).pack(side="left", padx=6)

        # RAM + estado inferior
        self.lbl_bottom = tk.Label(
            self,
            text="RAM: --  |  En espera de sensores...",
            font=("Consolas", 9),
            fg=TEXT_MUTED,
            bg=BG_ROOT,
        )
        self.lbl_bottom.pack(anchor="w", padx=20, pady=(6, 0))

    def _card(self, parent: tk.Frame, r: int, c: int, title: str, color: str) -> tuple[tk.Label, tk.Label]:
        parent.grid_columnconfigure(c, weight=1)
        f = tk.Frame(parent, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER, padx=16, pady=14)
        f.grid(row=r, column=c, sticky="nsew", padx=5, pady=5)
        tk.Label(f, text=title, font=("Segoe UI", 8, "bold"), fg=TEXT_MUTED, bg=BG_CARD).pack(anchor="w")
        v = tk.Label(f, text="—", font=("Segoe UI", 22, "bold"), fg=color, bg=BG_CARD)
        v.pack(anchor="w", pady=(4, 2))
        s = tk.Label(f, text="Leyendo...", font=("Segoe UI", 8), fg=TEXT_MUTED, bg=BG_CARD)
        s.pack(anchor="w")
        return v, s

    def _update_alpha(self, _val: Any) -> None:
        if self.overlay and self.overlay.winfo_exists():
            try:
                self.overlay.attributes("-alpha", float(self.var_alpha.get()))
            except tk.TclError:
                pass

    def _toggle_overlay(self) -> None:
        if self.overlay and self.overlay.winfo_exists():
            self.overlay.destroy()
            self.overlay = None
            self.deiconify()
            self.lift()
        else:
            self.withdraw()
            self.overlay = CompactOverlay(self, on_expand=self._toggle_overlay)
            self._update_alpha(None)

    def _toggle_csv(self) -> None:
        if not self.logging_csv:
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            self.csv_path = SCRIPT_DIR / f"zettak_monitor_{ts}.csv"
            with self.csv_path.open("w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(["hora", "fps", "cpu_load", "cpu_temp_c", "cpu_w", "gpu_load", "gpu_temp_c", "gpu_w", "total_w_est", "ram_pct"])
            self.logging_csv = True
            self.btn_csv.configure(text=f"■  Detener CSV ({self.csv_path.name})", bg="#7F1D1D", fg="#FFFFFF")
        else:
            self.logging_csv = False
            self.btn_csv.configure(text="●  Grabar sesión a CSV", bg=BG_CARD_ALT, fg=TEXT_MAIN)

    def _poll_loop(self) -> None:
        if not self.running:
            return
        threading.Thread(target=self._poll_worker, daemon=True).start()
        self.after(1500, self._poll_loop)

    def _poll_worker(self) -> None:
        data = read_wmi_sensors()
        nv = read_nvidia_smi()
        if nv:
            data.update({k: v for k, v in nv.items() if v is not None})
            data["source"] = f"{data.get('source', 'WMI')} + nvidia-smi"

        fps = read_rtss_fps()
        data["fps"] = fps

        # Calcular consumo total estimado (CPU W + GPU W + consumo base placa/RAM/SSD)
        cpu_w = data.get("cpu_watts")
        gpu_w = data.get("gpu_watts")
        if cpu_w is not None or gpu_w is not None:
            data["total_watts"] = round((cpu_w or 0.0) + (gpu_w or 0.0) + float(self.var_base_tdp.get()), 1)
        else:
            data["total_watts"] = None

        self.ui_queue.put(data)

    def _drain_queue(self) -> None:
        while not self.ui_queue.empty():
            d = self.ui_queue.get_nowait()
            self._apply_data(d)
        self.after(150, self._drain_queue)

    def _apply_data(self, d: dict[str, Any]) -> None:
        fps = d.get("fps")
        self.v_fps.configure(text=f"{fps:.0f}" if fps is not None else "N/D")
        self.s_fps.configure(text="Lectura RTSS activa" if fps is not None else "Abre RivaTuner/Afterburner para FPS")

        ct = d.get("cpu_temp")
        cl = d.get("cpu_load")
        cw = d.get("cpu_watts")
        self.v_cpu.configure(text=f"{ct:.0f} °C" if ct is not None else f"{cl:.0f}%" if cl is not None else "N/D")
        self.s_cpu.configure(
            text=f"Uso: {cl:.0f}%  |  Consumo: {cw:.1f} W" if (cl is not None and cw is not None)
            else f"Uso: {cl:.0f}%  |  Temp/W requiere LibreHardwareMonitor" if cl is not None
            else "Sin sensor CPU"
        )

        gt = d.get("gpu_temp")
        gl = d.get("gpu_load")
        gw = d.get("gpu_watts")
        self.v_gpu.configure(text=f"{gt:.0f} °C" if gt is not None else f"{gl:.0f}%" if gl is not None else "N/D")
        self.s_gpu.configure(
            text=f"Uso: {gl:.0f}%  |  Consumo: {gw:.1f} W" if (gl is not None and gw is not None)
            else f"Uso: {gl:.0f}%  |  Temp/W requiere LHM o NVIDIA" if gl is not None
            else "Sin sensor GPU dedicado"
        )

        tw = d.get("total_watts")
        self.v_pwr.configure(text=f"{tw:.1f} W" if tw is not None else "N/D")
        self.s_pwr.configure(
            text=f"CPU: {cw or 0:.1f}W + GPU: {gw or 0:.1f}W + Base: {self.var_base_tdp.get():.0f}W"
            if tw is not None
            else "Abre LibreHardwareMonitor o usa NVIDIA"
        )

        self.lbl_source.configure(text=f"Fuente de sensores: {d.get('source', 'N/D')}")
        self.lbl_bottom.configure(
            text=f"RAM: {d.get('ram_txt', '--')} ({d.get('ram_pct', 0):.0f}%)  |  Presiona F8 para alternar Overlay"
        )

        if self.overlay and self.overlay.winfo_exists():
            self.overlay.update_data(d)

        if self.logging_csv and self.csv_path:
            try:
                with self.csv_path.open("a", newline="", encoding="utf-8") as f:
                    csv.writer(f).writerow([
                        datetime.datetime.now().strftime("%H:%M:%S"),
                        fps if fps is not None else "",
                        cl if cl is not None else "",
                        ct if ct is not None else "",
                        cw if cw is not None else "",
                        gl if gl is not None else "",
                        gt if gt is not None else "",
                        gw if gw is not None else "",
                        tw if tw is not None else "",
                        d.get("ram_pct", ""),
                    ])
            except OSError:
                pass

    def _on_close(self) -> None:
        self.running = False
        self.destroy()


def main() -> None:
    app = ZettaKMonitorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
