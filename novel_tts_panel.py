# -*- coding: utf-8 -*-
"""「小说朗读」tab — Qwen role split + IndexTTS2 (default) / CosyVoice2 synthesis.

Imported by main.py; stays in the same process as the app (no torch).
Synthesis is delegated to novel_tts_worker.py inside the engine's venv.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

import novel_tts as nt

# Filled in by main.py after this module is imported? No — this module
# receives Tk / ttk / filedialog / messagebox / ToolPanel via bind().
tk = None
ttk = None
filedialog = None
messagebox = None
ToolPanel = object
resolve_novel_tts_ollama_model_choice = None
list_ollama_models_for_ui = None
set_novel_tts_ollama_model_config = None
DEFAULT_OLLAMA_MODEL = nt.DEFAULT_OLLAMA_MODEL
open_folder_in_explorer = None
get_tts_root_config = None
set_tts_root_config = None
get_tts_output_dir_config = None
set_tts_output_dir_config = None
get_tts_export_wav_config = None
set_tts_export_wav_config = None
get_tts_preset_refs_config = None
set_tts_preset_refs_config = None
get_tts_engine_config = None
set_tts_engine_config = None
get_indextts_root_config = None
set_indextts_root_config = None


def bind(ns: dict) -> None:
    """Wire this module to names defined in main.py (avoids circular imports)."""
    g = globals()
    for name in (
        "tk", "ttk", "filedialog", "messagebox", "ToolPanel",
        "resolve_novel_tts_ollama_model_choice", "list_ollama_models_for_ui",
        "set_novel_tts_ollama_model_config", "DEFAULT_OLLAMA_MODEL",
        "open_folder_in_explorer",
        "get_tts_root_config", "set_tts_root_config",
        "get_tts_output_dir_config", "set_tts_output_dir_config",
        "get_tts_export_wav_config", "set_tts_export_wav_config",
        "get_tts_preset_refs_config", "set_tts_preset_refs_config",
        "get_tts_engine_config", "set_tts_engine_config",
        "get_indextts_root_config", "set_indextts_root_config",
    ):
        if name in ns:
            g[name] = ns[name]


def _make_panel_class():
    class NovelTtsPanel(ToolPanel):  # type: ignore[misc,valid-type]
        TAB_TITLE = "小说朗读"
        PRESET_LABELS = [(pid, nt.preset_choice_label(pid)) for pid in nt.VOICE_PRESETS]

        def __init__(self, master, app) -> None:
            super().__init__(master, app)
            self._script: Optional[Dict[str, Any]] = None
            self._source_sha = ""
            self._proc: Optional[subprocess.Popen] = None
            self._cancel = threading.Event()
            self._phase = ""  # analyze | synth | ""
            self._role_rows: List[dict] = []
            self._preset_ref_vars: Dict[str, Any] = {}
            self._title_touched = False
            self._busy_btns: list = []
            self.title_var = tk.StringVar()
            self.model_var = tk.StringVar(value=resolve_novel_tts_ollama_model_choice())
            self.out_dir_var = tk.StringVar(value=str(get_tts_output_dir_config()))
            self.export_wav_var = tk.BooleanVar(value=bool(get_tts_export_wav_config()))
            self._engine = self._config_engine()
            self.engine_var = tk.StringVar(value=nt.ENGINE_LABELS[self._engine])
            self.voice_info_var = tk.StringVar(value="")
            self._voices: List[Dict[str, str]] = []
            self._role_voice_choice: Dict[str, str] = {}
            self._voice_bar = None
            self._model_combo = None
            self._text = None
            self._role_host = None
            self._role_canvas = None
            self._role_inner = None
            self._cancel_btn = None
            self._analyze_btn = None
            self._synth_btn = None
            self._oneclick_btn = None
            self._reload_voices(log=False)
            self._build()
            self._start_polling()
            self.after(200, self._refresh_models_async)

        # ---------------------------------------------------------- engine / voices
        @staticmethod
        def _config_engine() -> str:
            try:
                return nt.normalize_engine(get_tts_engine_config() if get_tts_engine_config else None)
            except Exception:
                return nt.DEFAULT_ENGINE

        def _indextts_root(self) -> Path:
            try:
                if get_indextts_root_config:
                    return Path(get_indextts_root_config())
            except Exception:
                pass
            return nt.DEFAULT_INDEXTTS_ROOT

        def _voices_dir(self) -> Path:
            return nt.indextts_voices_dir(self._indextts_root())

        def _reload_voices(self, log: bool = True) -> None:
            vdir = self._voices_dir()
            try:
                nt.ensure_voices_json(vdir)
            except Exception:
                pass
            self._voices = nt.discover_voices(vdir)
            pending = nt.untrimmed_voice_sources(vdir)
            msg = f"声线库 {len(self._voices)} 个：{vdir}"
            if pending:
                msg += f"（另有 {len(pending)} 个新文件未截取，点「刷新声线」自动截 13 秒）"
            self.voice_info_var.set(msg)
            if log:
                self._log(msg)

        def _voice_labels(self) -> List[str]:
            return [nt.voice_choice_label(v) for v in self._voices]

        def _voice_by_label(self) -> Dict[str, str]:
            return {nt.voice_choice_label(v): v["name"] for v in self._voices}

        def _voice_label(self, name: str) -> str:
            for v in self._voices:
                if v["name"] == name:
                    return nt.voice_choice_label(v)
            return name

        def _refresh_voices(self) -> None:
            """Re-scan the voice folder; cut 13 s prompts for newly dropped long files."""
            vdir = self._voices_dir()
            pending = nt.untrimmed_voice_sources(vdir)
            if not pending:
                self._reload_voices()
                self._rerender_roles()
                return

            def work() -> None:
                ffmpeg = Path(r"D:\ffmpeg\bin\ffmpeg.exe")
                if not ffmpeg.is_file():
                    found = shutil.which("ffmpeg")
                    ffmpeg = Path(found) if found else ffmpeg
                for src in pending:
                    try:
                        dst = nt.make_voice_prompt(src, ffmpeg)
                        self._emit(("log", f"已截取参考音频：{dst.name}"))
                    except Exception as e:
                        self._emit(("log", f"截取失败 {src.name}：{e}"))
                self._emit(("voices_refreshed",))

            self._log(f"发现 {len(pending)} 个新声音文件，正在截取 13 秒参考片段…")
            threading.Thread(target=work, daemon=True, name="tts-voice-trim").start()

        def _open_voices_dir(self) -> None:
            try:
                d = self._voices_dir()
                d.mkdir(parents=True, exist_ok=True)
                open_folder_in_explorer(d)
            except Exception as e:
                messagebox.showerror("打开失败", str(e), parent=self)

        def _on_engine_selected(self, _event=None) -> None:
            lab = (self.engine_var.get() or "").strip()
            engine = next((k for k, v in nt.ENGINE_LABELS.items() if v == lab), nt.DEFAULT_ENGINE)
            self._remember_role_choices()
            self._engine = engine
            try:
                if set_tts_engine_config:
                    set_tts_engine_config(engine)
            except Exception:
                traceback.print_exc()
            self._update_engine_widgets()
            self._rerender_roles()
            self.app._set_status(f"小说朗读引擎：{lab}")

        def _update_engine_widgets(self) -> None:
            is_itts = self._engine == nt.ENGINE_INDEXTTS2
            bar = self._voice_bar
            if bar is not None:
                if is_itts:
                    bar.pack(fill=tk.X, pady=(2, 0), before=self._role_label)
                else:
                    bar.pack_forget()
            head = getattr(self, "_refs_toggle_btn", None)
            if head is not None:
                if is_itts:
                    if self._refs_visible:
                        self._toggle_preset_refs()
                    head.master.pack_forget()
                else:
                    head.master.pack(fill=tk.X, pady=(4, 0), after=self._role_wrap)

        def _rerender_roles(self) -> None:
            rows = (self._script or {}).get("characters") or []
            self._render_role_table(rows)

        def _remember_role_choices(self) -> None:
            if self._engine != nt.ENGINE_INDEXTTS2:
                return
            for rec in self._role_rows:
                name = rec["id_by_label"].get((rec["var"].get() or "").strip())
                if rec["id"] and name:
                    self._role_voice_choice[str(rec["id"])] = name

        # ---------------------------------------------------------- drop
        def drop_targets(self) -> list:
            widgets = [self]
            if self._text is not None:
                widgets.append(self._text)
            return widgets

        def add_dropped(self, paths) -> int:
            txts = []
            for p in paths or []:
                try:
                    path = Path(p)
                except Exception:
                    continue
                if path.is_file() and path.suffix.lower() == ".txt":
                    txts.append(path)
            if not txts:
                return 0
            self._load_txt(txts[0])
            return 1

        # ---------------------------------------------------------- UI
        def _build(self) -> None:
            pad = {"padx": 12, "pady": 4}
            outer = ttk.Frame(self, style="TFrame")
            outer.pack(fill=tk.BOTH, expand=True, **pad)

            hint = ttk.Label(
                outer,
                text="把小说粘贴到下面（或导入 / 拖入 .txt）。先「分析角色」核对声线，再「生成语音」；也可以「一键生成」。默认用 IndexTTS2 按声线库里的参考音频克隆声音；合成前会先把 Qwen 从显存卸掉。可取消、可续跑。",
                style="Muted.TLabel",
                wraplength=980,
                justify=tk.LEFT,
            )
            hint.pack(anchor=tk.W, pady=(0, 4))

            top = ttk.Frame(outer, style="Card.TFrame")
            top.pack(fill=tk.X, pady=(0, 4))
            ttk.Label(top, text="标题：", style="Card.TLabel").pack(side=tk.LEFT)
            title_ent = ttk.Entry(top, textvariable=self.title_var, width=48)
            title_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
            title_ent.bind("<Key>", lambda e: self._mark_title_touched())
            ttk.Label(top, text="Ollama 模型：", style="Card.TLabel").pack(side=tk.LEFT)
            self._model_combo = ttk.Combobox(
                top, textvariable=self.model_var, width=22, state="readonly"
            )
            self._model_combo.pack(side=tk.LEFT)
            self._model_combo.bind("<<ComboboxSelected>>", self._on_model_selected)
            ttk.Button(top, text="刷新", command=self._refresh_models_async, width=6).pack(
                side=tk.LEFT, padx=(4, 0)
            )

            # Text box
            text_fr = ttk.Frame(outer, style="Card.TFrame")
            text_fr.pack(fill=tk.BOTH, expand=True)
            self._text = tk.Text(text_fr, wrap=tk.WORD, height=10, undo=True)
            self.app.style_text_widget(self._text)
            scroll = ttk.Scrollbar(text_fr, orient=tk.VERTICAL, command=self._text.yview)
            self._text.configure(yscrollcommand=scroll.set)
            self._text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            scroll.pack(side=tk.LEFT, fill=tk.Y)
            self._text.bind("<<Modified>>", self._on_text_modified)

            btn = ttk.Frame(outer, style="Card.TFrame")
            btn.pack(fill=tk.X, pady=(6, 2))
            ttk.Button(btn, text="导入 txt", command=self._import_txt).pack(side=tk.LEFT)
            self._analyze_btn = ttk.Button(btn, text="分析角色", command=self._start_analyze)
            self._analyze_btn.pack(side=tk.LEFT, padx=(8, 0))
            self._synth_btn = ttk.Button(btn, text="生成语音", command=self._start_synth, state=tk.DISABLED)
            self._synth_btn.pack(side=tk.LEFT, padx=(8, 0))
            self._oneclick_btn = ttk.Button(
                btn, text="一键生成", command=self._start_oneclick, style="Primary.TButton"
            )
            self._oneclick_btn.pack(side=tk.LEFT, padx=(8, 0))
            self._cancel_btn = ttk.Button(btn, text="取消", command=self._cancel_current, state=tk.DISABLED)
            self._cancel_btn.pack(side=tk.LEFT, padx=(8, 0))
            eng_cb = ttk.Combobox(
                btn, textvariable=self.engine_var, values=list(nt.ENGINE_LABELS.values()),
                state="readonly", width=30,
            )
            eng_cb.pack(side=tk.RIGHT)
            eng_cb.bind("<<ComboboxSelected>>", self._on_engine_selected)
            ttk.Label(btn, text="语音引擎：", style="Card.TLabel").pack(side=tk.RIGHT)
            out = ttk.Frame(outer, style="Card.TFrame")
            out.pack(fill=tk.X, pady=(2, 2))
            ttk.Checkbutton(
                out, text="同时导出 wav", variable=self.export_wav_var,
                command=lambda: set_tts_export_wav_config(bool(self.export_wav_var.get())),
            ).pack(side=tk.LEFT)
            ttk.Label(out, text="输出：", style="Muted.TLabel").pack(side=tk.LEFT, padx=(16, 0))
            ttk.Label(out, textvariable=self.out_dir_var, style="Muted.TLabel").pack(
                side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8)
            )
            ttk.Button(out, text="打开输出目录", command=self._open_out_dir).pack(side=tk.RIGHT)
            ttk.Button(out, text="更改…", command=self._choose_out_dir).pack(side=tk.RIGHT, padx=(0, 6))

            # Role table
            vbar = ttk.Frame(outer, style="Card.TFrame")
            self._voice_bar = vbar
            ttk.Label(vbar, textvariable=self.voice_info_var, style="Muted.TLabel").pack(
                side=tk.LEFT, fill=tk.X, expand=True
            )
            ttk.Button(vbar, text="打开声线文件夹", command=self._open_voices_dir).pack(side=tk.RIGHT)
            ttk.Button(vbar, text="刷新声线", command=self._refresh_voices).pack(side=tk.RIGHT, padx=(0, 6))
            role_lab = ttk.Label(outer, text="角色配音（分析完成后可改声线）", style="Muted.TLabel")
            role_lab.pack(anchor=tk.W, pady=(6, 0))
            self._role_label = role_lab
            role_wrap = ttk.Frame(outer, style="Card.TFrame")
            role_wrap.pack(fill=tk.BOTH, expand=False)
            self._role_wrap = role_wrap
            self._role_canvas = tk.Canvas(role_wrap, height=88, highlightthickness=0)
            self.app.style_text_widget(self._role_canvas) if hasattr(self.app, "style_text_widget") else None
            try:
                self._role_canvas.configure(background=self.app.UI_CARD, highlightthickness=0)
            except Exception:
                pass
            rscroll = ttk.Scrollbar(role_wrap, orient=tk.VERTICAL, command=self._role_canvas.yview)
            self._role_inner = ttk.Frame(self._role_canvas, style="Card.TFrame")
            self._role_inner.bind(
                "<Configure>",
                lambda e: self._role_canvas.configure(scrollregion=self._role_canvas.bbox("all")),
            )
            self._role_window = self._role_canvas.create_window((0, 0), window=self._role_inner, anchor="nw")
            self._role_canvas.configure(yscrollcommand=rscroll.set)
            self._role_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            rscroll.pack(side=tk.LEFT, fill=tk.Y)
            self._role_canvas.bind(
                "<Configure>",
                lambda e: self._role_canvas.itemconfigure(self._role_window, width=e.width),
            )
            self._render_role_table([])
            self._build_preset_refs(outer)
            self._update_engine_widgets()

            self._make_progress(outer)
            self._make_log(outer)
            self._busy_btns = [self._analyze_btn, self._synth_btn, self._oneclick_btn]

        def _build_preset_refs(self, parent) -> None:
            self._refs_visible = False
            head = ttk.Frame(parent, style="Card.TFrame")
            head.pack(fill=tk.X, pady=(4, 0))
            self._refs_toggle_btn = ttk.Button(
                head, text="▶ 声线参考音频（可选，零样本克隆）", command=self._toggle_preset_refs, width=36
            )
            self._refs_toggle_btn.pack(side=tk.LEFT)
            box = ttk.Frame(parent, style="Card.TFrame")
            self._refs_box = box
            saved = get_tts_preset_refs_config() or {}
            grid = ttk.Frame(box, style="Card.TFrame")
            grid.pack(fill=tk.X, padx=6, pady=4)
            for i, (pid, label) in enumerate(self.PRESET_LABELS):
                row, col = divmod(i, 2)
                cell = ttk.Frame(grid, style="Card.TFrame")
                cell.grid(row=row, column=col, sticky="ew", padx=(0, 10), pady=2)
                ttk.Label(cell, text=label + "：", style="Card.TLabel", width=18).pack(side=tk.LEFT)
                var = tk.StringVar(value=str(saved.get(pid) or ""))
                self._preset_ref_vars[pid] = var
                ttk.Entry(cell, textvariable=var, width=28).pack(side=tk.LEFT, fill=tk.X, expand=True)
                ttk.Button(cell, text="浏览…", width=6, command=lambda p=pid: self._browse_ref(p)).pack(
                    side=tk.LEFT, padx=(4, 0)
                )
            grid.columnconfigure(0, weight=1)
            grid.columnconfigure(1, weight=1)

        def _toggle_preset_refs(self) -> None:
            self._refs_visible = not self._refs_visible
            if self._refs_visible:
                self._refs_box.pack(fill=tk.X, pady=(0, 2), after=self._refs_toggle_btn.master)
                self._refs_toggle_btn.configure(text="▼ 声线参考音频（可选，零样本克隆）")
            else:
                self._refs_box.pack_forget()
                self._refs_toggle_btn.configure(text="▶ 声线参考音频（可选，零样本克隆）")

        def _browse_ref(self, preset_id: str) -> None:
            path = filedialog.askopenfilename(
                parent=self,
                title="选择参考音频",
                filetypes=[("WAV 音频", "*.wav"), ("所有文件", "*.*")],
            )
            if path:
                self._preset_ref_vars[preset_id].set(path)
                self._save_preset_refs()

        def _collect_preset_refs(self) -> Dict[str, str]:
            refs = {}
            for pid, var in self._preset_ref_vars.items():
                val = (var.get() or "").strip()
                if val:
                    refs[pid] = val
            return refs

        def _save_preset_refs(self) -> None:
            try:
                set_tts_preset_refs_config(self._collect_preset_refs())
            except Exception:
                traceback.print_exc()

        def _render_role_table(self, rows: List[dict]) -> None:
            for child in self._role_inner.winfo_children():
                child.destroy()
            self._role_rows = []
            header = ttk.Frame(self._role_inner, style="Card.TFrame")
            header.pack(fill=tk.X)
            ttk.Label(header, text="角色", style="Muted.TLabel", width=18).pack(side=tk.LEFT)
            ttk.Label(header, text="首句", style="Muted.TLabel", width=22).pack(side=tk.LEFT)
            ttk.Label(header, text="句数", style="Muted.TLabel", width=6).pack(side=tk.LEFT)
            ttk.Label(header, text="声线", style="Muted.TLabel").pack(side=tk.LEFT)
            is_itts = self._engine == nt.ENGINE_INDEXTTS2
            if is_itts:
                labels = self._voice_labels()
                id_by_label = self._voice_by_label()
                role_voices = nt.default_role_voices(rows, self._voices, keep=self._role_voice_choice)
            else:
                labels = [lab for _pid, lab in self.PRESET_LABELS]
                id_by_label = {lab: pid for pid, lab in self.PRESET_LABELS}
                role_voices = {}
            if is_itts and not self._voices:
                ttk.Label(
                    self._role_inner,
                    text=f"（声线库是空的：把参考音频放进 {self._voices_dir()} 后点「刷新声线」）",
                    style="Muted.TLabel",
                ).pack(anchor=tk.W, pady=4)
            if not rows:
                ttk.Label(
                    self._role_inner, text="（还没有分析结果）", style="Muted.TLabel"
                ).pack(anchor=tk.W, pady=4)
                return
            for row in rows:
                fr = ttk.Frame(self._role_inner, style="Card.TFrame")
                fr.pack(fill=tk.X, pady=1)
                display = str(row.get("display_name") or row.get("name") or row.get("id") or "")
                ttk.Label(fr, text=display, style="Card.TLabel", width=18).pack(side=tk.LEFT)
                first = str(row.get("first_line") or "").replace("\n", " ")
                if len(first) > 20:
                    first = first[:20] + "…"
                ttk.Label(fr, text=first, style="Muted.TLabel", width=22).pack(side=tk.LEFT)
                ttk.Label(fr, text=str(row.get("line_count") or 0), style="Card.TLabel", width=6).pack(side=tk.LEFT)
                if is_itts:
                    label = self._voice_label(role_voices.get(str(row.get("id")), ""))
                else:
                    preset = nt.normalize_preset_id(row.get("preset") or nt.DEFAULT_NARRATOR_PRESET)
                    label = nt.preset_choice_label(preset)
                var = tk.StringVar(value=label)
                cb = ttk.Combobox(fr, textvariable=var, values=labels, state="readonly", width=44)
                cb.pack(side=tk.LEFT, fill=tk.X, expand=True)
                rec = {"id": row.get("id"), "var": var, "id_by_label": id_by_label}
                self._role_rows.append(rec)

        def _role_voices_from_table(self) -> Dict[str, str]:
            """IndexTTS2: role id → voice name (defaults filled for untouched rows)."""
            rows = (self._script or {}).get("characters") or []
            self._remember_role_choices()
            return nt.default_role_voices(rows, self._voices, keep=self._role_voice_choice)

        def _role_presets_from_table(self) -> Dict[str, str]:
            if self._engine == nt.ENGINE_INDEXTTS2:
                return {}
            mapping = {}
            for rec in self._role_rows:
                lab = (rec["var"].get() or "").strip()
                pid = rec["id_by_label"].get(lab)
                if rec["id"] and pid:
                    mapping[rec["id"]] = pid
            return mapping

        # ---------------------------------------------------------- text / title
        def _mark_title_touched(self) -> None:
            self._title_touched = True

        def _on_text_modified(self, _event=None) -> None:
            try:
                self._text.edit_modified(False)
            except Exception:
                pass
            if self._title_touched:
                return
            text = self._get_text()
            self.title_var.set(nt.title_from_text(text))

        def _get_text(self) -> str:
            if self._text is None:
                return ""
            return self._text.get("1.0", "end-1c")

        def _set_text(self, text: str) -> None:
            self._text.delete("1.0", tk.END)
            self._text.insert("1.0", text)
            try:
                self._text.edit_modified(False)
            except Exception:
                pass
            if not self._title_touched or not (self.title_var.get() or "").strip():
                self.title_var.set(nt.title_from_text(text))
                self._title_touched = False

        def _import_txt(self) -> None:
            path = filedialog.askopenfilename(
                parent=self,
                title="导入小说 txt",
                filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            )
            if path:
                self._load_txt(Path(path))

        def _load_txt(self, path: Path) -> None:
            try:
                text = nt.read_text_file(path)
            except Exception as e:
                messagebox.showerror("读取失败", str(e), parent=self)
                return
            self._title_touched = False
            self._set_text(text)
            self._script = None
            self._source_sha = ""
            if self._synth_btn is not None:
                self._synth_btn.configure(state=tk.DISABLED)
            self._render_role_table([])
            self._log(f"已导入 {path}（{len(text)} 字）")
            self.app._set_status(f"已导入小说：{path.name}")

        def _choose_out_dir(self) -> None:
            d = filedialog.askdirectory(
                parent=self, title="选择小说朗读输出目录",
                initialdir=str(get_tts_output_dir_config()),
            )
            if d:
                p = set_tts_output_dir_config(Path(d))
                self.out_dir_var.set(str(p))

        def _open_out_dir(self) -> None:
            p = get_tts_output_dir_config()
            title = (self.title_var.get() or "").strip()
            folder = nt.output_paths(p, title or "未命名")["folder"]
            target = folder if folder.is_dir() else p
            try:
                target.mkdir(parents=True, exist_ok=True)
                open_folder_in_explorer(target)
            except Exception as e:
                messagebox.showerror("打开失败", str(e), parent=self)

        def refresh_from_config(self) -> None:
            self.out_dir_var.set(str(get_tts_output_dir_config()))
            self.export_wav_var.set(bool(get_tts_export_wav_config()))
            self.model_var.set(resolve_novel_tts_ollama_model_choice())
            engine = self._config_engine()
            if engine != self._engine:
                self.engine_var.set(nt.ENGINE_LABELS[engine])
                self._on_engine_selected()
            else:
                self._reload_voices(log=False)
                self._rerender_roles()

        # ---------------------------------------------------------- models
        def _on_model_selected(self, _event=None) -> None:
            name = (self.model_var.get() or "").strip()
            if name:
                set_novel_tts_ollama_model_config(name)
                self.app._set_status(f"已选择 Ollama 模型：{name}")

        def _refresh_models_async(self) -> None:
            def work() -> None:
                try:
                    names = list_ollama_models_for_ui()
                except Exception:
                    names = []
                self._emit(("models", names))

            threading.Thread(target=work, daemon=True, name="tts-ollama-list").start()

        # ---------------------------------------------------------- busy / cancel
        def _set_busy(self, busy: bool, phase: str = "") -> None:
            self._busy = busy
            self._phase = phase if busy else ""
            state_idle = tk.DISABLED if busy else tk.NORMAL
            if self._analyze_btn:
                self._analyze_btn.configure(state=state_idle)
            if self._oneclick_btn:
                self._oneclick_btn.configure(state=state_idle)
            if self._synth_btn:
                can = (not busy) and self._script is not None
                self._synth_btn.configure(state=tk.NORMAL if can else tk.DISABLED)
            if self._cancel_btn:
                self._cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)

        def _cancel_jobs(self) -> None:
            self._cancel_current()

        def _cancel_current(self) -> None:
            if not self._busy:
                return
            self._cancel.set()
            self.progress_text_var.set("正在取消…")
            # Cooperative cancel for the worker; then terminate only our process.
            try:
                if self._script:
                    paths = nt.output_paths(get_tts_output_dir_config(), self._script.get("title") or "未命名")
                    paths["cancel"].write_text("1", encoding="utf-8")
            except Exception:
                pass
            proc = self._proc
            if proc is not None and proc.poll() is None:
                def _term() -> None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass

                threading.Thread(target=_term, daemon=True, name="tts-cancel").start()

        # ---------------------------------------------------------- analyze / synth
        def _current_title(self) -> str:
            t = (self.title_var.get() or "").strip()
            return t or nt.title_from_text(self._get_text())

        def _start_analyze(self) -> None:
            if self._busy:
                return
            text = self._get_text().strip()
            if not text:
                messagebox.showwarning("提示", "请先粘贴或导入小说文本。", parent=self)
                return
            self._run_analyze(text, then_synth=False)

        def _start_synth(self) -> None:
            if self._busy:
                return
            if not self._script:
                messagebox.showwarning("提示", "请先点「分析角色」，或直接「一键生成」。", parent=self)
                return
            self._run_synth()

        def _start_oneclick(self) -> None:
            if self._busy:
                return
            text = self._get_text().strip()
            if not text:
                messagebox.showwarning("提示", "请先粘贴或导入小说文本。", parent=self)
                return
            sha = __import__("hashlib").sha256(text.encode("utf-8")).hexdigest()
            if self._script and self._source_sha == sha:
                self._run_synth()
            else:
                self._run_analyze(text, then_synth=True)

        def _run_analyze(self, text: str, then_synth: bool) -> None:
            self._cancel.clear()
            model = (self.model_var.get() or "").strip() or resolve_novel_tts_ollama_model_choice() or DEFAULT_OLLAMA_MODEL
            try:
                set_novel_tts_ollama_model_config(model)
            except Exception:
                pass
            title = self._current_title()
            self.progress_var.set(0.0)
            self.progress_text_var.set("正在分析角色…")
            self._set_busy(True, "analyze")
            self._log(f"开始分析「{title}」（{len(text)} 字，模型 {model}）")
            self.app._set_status(f"小说朗读：正在用 {model} 分析角色…")

            def work() -> None:
                try:
                    script = nt.analyze_text(
                        text,
                        title=title,
                        model=model,
                        on_progress=lambda m: self._emit(("log", m)),
                        cancel_check=self._cancel.is_set,
                    )
                    self._emit(("analyzed", script, then_synth, text))
                except Exception as e:
                    if self._cancel.is_set() or "cancelled" in str(e).lower():
                        self._emit(("cancelled", "analyze"))
                    else:
                        traceback.print_exc()
                        self._emit(("error", f"分析失败：{type(e).__name__}: {e}"))

            threading.Thread(target=work, daemon=True, name="tts-analyze").start()

        def _apply_script(self, script: Dict[str, Any], source_text: str) -> None:
            self._script = script
            self._source_sha = __import__("hashlib").sha256(source_text.encode("utf-8")).hexdigest()
            if not (self.title_var.get() or "").strip():
                self.title_var.set(script.get("title") or "")
            self._role_voice_choice = {}
            self._render_role_table(script.get("characters") or [])
            for note in script.get("attribution_notes") or []:
                self._log("· " + note)
            nseg = len(script.get("segments") or [])
            nch = len(script.get("characters") or [])
            self._log(f"分析完成：{nseg} 个片段，{nch} 个角色。可改声线后点「生成语音」。")

        def _prepared_script(self) -> Optional[Dict[str, Any]]:
            if not self._script:
                return None
            script = json.loads(json.dumps(self._script, ensure_ascii=False))
            mapping = self._role_presets_from_table()
            if mapping:
                script["segments"] = nt.apply_role_presets(script.get("segments") or [], mapping)
                script["role_presets"] = mapping
                for row in script.get("characters") or []:
                    if row.get("id") in mapping:
                        row["preset"] = mapping[row["id"]]
                        row["preset_label"] = nt.preset_choice_label(mapping[row["id"]])
            refs = self._collect_preset_refs()
            script["preset_refs"] = refs
            self._save_preset_refs()
            if self._engine == nt.ENGINE_INDEXTTS2:
                voices = self._role_voices_from_table()
                script["role_voices"] = voices
                script["segments"] = nt.apply_role_voices(script.get("segments") or [], voices)
                for row in script.get("characters") or []:
                    if row.get("id") in voices:
                        row["voice"] = voices[row["id"]]
            script["engine"] = self._engine
            script["title"] = self._current_title()
            return script

        def _run_synth(self) -> None:
            script = self._prepared_script()
            if not script:
                return
            tts_root = get_tts_root_config()
            engine = self._engine
            itts_root = self._indextts_root()
            if engine == nt.ENGINE_INDEXTTS2:
                self._reload_voices(log=False)
                if not self._voices:
                    messagebox.showerror(
                        "声线库是空的",
                        f"请把参考音频（*_prompt.wav，或长音频后点「刷新声线」）放进：\n{self._voices_dir()}",
                        parent=self,
                    )
                    return
                try:
                    py = nt.indextts_python(itts_root)
                except FileNotFoundError as e:
                    messagebox.showerror(
                        "未找到 IndexTTS2 环境",
                        f"{e}\n\n请在「⚙ 设定」里把 IndexTTS2 目录指到安装位置（默认 D:\\workspace\\king\\indextts2），"
                        "或把语音引擎切回 CosyVoice2。",
                        parent=self,
                    )
                    return
            else:
                try:
                    py = nt.tts_python(tts_root)
                except FileNotFoundError as e:
                    messagebox.showerror(
                        "未找到 CosyVoice 环境",
                        f"{e}\n\n请在「⚙ 设定」里把 TTS 根目录指到 CosyVoice 安装位置（默认 D:\\workspace\\king\\tts）。",
                        parent=self,
                    )
                    return
            worker = Path(__file__).resolve().parent / "novel_tts_worker.py"
            if not worker.is_file():
                messagebox.showerror("缺少脚本", f"未找到 {worker}", parent=self)
                return
            out_dir = get_tts_output_dir_config()
            set_tts_output_dir_config(out_dir)
            set_tts_export_wav_config(bool(self.export_wav_var.get()))
            paths = nt.output_paths(out_dir, script["title"])
            paths["folder"].mkdir(parents=True, exist_ok=True)
            paths["segments"].mkdir(parents=True, exist_ok=True)
            try:
                src = self._get_text()
                if src and src.strip():
                    (paths["folder"] / "source.txt").write_text(src, encoding="utf-8")
            except OSError:
                pass
            if paths["cancel"].is_file():
                try:
                    paths["cancel"].unlink()
                except OSError:
                    pass
            nt.write_json(paths["script"], script)
            job = {
                "tts_root": str(tts_root),
                "model_dir": str(nt.default_model_dir(tts_root)),
                "output_dir": str(out_dir),
                "folder": str(paths["folder"]),
                "script": script,
                "cancel_file": str(paths["cancel"]),
                "progress_file": str(paths["progress"]),
                "export_mp3": True,
                "export_wav": bool(self.export_wav_var.get()),
                "engine": engine,
                "indextts_root": str(itts_root),
                "voice_paths": {v["name"]: v["path"] for v in self._voices},
                "ollama_host": nt.DEFAULT_OLLAMA_HOST,
                "vram_guard_mib": nt.VRAM_GUARD_MIB,
                "hf_home": r"D:\workspace\king\hf-cache",
                "modelscope_cache": r"D:\workspace\king\tts\modelscope-cache",
            }
            job_path = paths["folder"] / "job.json"
            nt.write_json(job_path, job)
            pending = nt.pending_segments(script.get("segments") or [], paths["segments"])
            total = sum(
                1
                for s in script.get("segments") or []
                if not nt.is_scene_break(str(s.get("text") or "")) and (s.get("tts_text") or "").strip()
            )
            done = total - len(pending)
            self._cancel.clear()
            self.progress_var.set(100.0 * done / total if total else 0.0)
            self.progress_text_var.set(f"准备合成：{done}/{total} 已存在，待合成 {len(pending)}")
            self._set_busy(True, "synth")
            self._log(f"开始合成「{script['title']}」（{nt.ENGINE_LABELS[engine]}）→ {paths['folder']}（续跑跳过 {done} 段）")
            if engine == nt.ENGINE_INDEXTTS2:
                for rid, vname in (script.get("role_voices") or {}).items():
                    self._log(f"  {rid} → {self._voice_label(vname)}")
            self.app._set_status(f"小说朗读：正在合成 {len(pending)} 段…")

            def work() -> None:
                try:
                    popen_kw: dict = {}
                    if os.name == "nt":
                        popen_kw["creationflags"] = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
                    env = dict(os.environ)
                    env["PYTHONIOENCODING"] = "utf-8"
                    env["PYTHONUTF8"] = "1"
                    if engine == nt.ENGINE_INDEXTTS2:
                        env.setdefault("HF_HOME", r"D:\workspace\king\hf-cache")
                        env.setdefault("HF_HUB_CACHE", r"D:\workspace\king\hf-cache\hub")
                        env.setdefault("MODELSCOPE_CACHE", r"D:\workspace\king\tts\modelscope-cache")
                        env.pop("VIRTUAL_ENV", None)
                        try:
                            dropped = nt.ollama_unload_all(nt.DEFAULT_OLLAMA_HOST)
                            if dropped:
                                self._emit(("log", f"已从显存卸载 Ollama 模型：{', '.join(dropped)}"))
                        except Exception:
                            pass
                    popen_kw["env"] = env
                    proc = subprocess.Popen(
                        [str(py), str(worker), "--job", str(job_path)],
                        cwd=str(Path(__file__).resolve().parent),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        **popen_kw,
                    )
                    self._proc = proc
                    # Watch progress.json alongside stdout.
                    def watch() -> None:
                        last = ""
                        while proc.poll() is None:
                            try:
                                if paths["progress"].is_file():
                                    data = json.loads(paths["progress"].read_text(encoding="utf-8"))
                                    blob = json.dumps(data, sort_keys=True)
                                    if blob != last:
                                        last = blob
                                        self._emit(("progress", data))
                            except Exception:
                                pass
                            time.sleep(0.4)
                        try:
                            if paths["progress"].is_file():
                                data = json.loads(paths["progress"].read_text(encoding="utf-8"))
                                self._emit(("progress", data))
                        except Exception:
                            pass

                    threading.Thread(target=watch, daemon=True, name="tts-progress").start()
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        line = line.rstrip("\n")
                        if line:
                            self._emit(("log", line))
                    rc = proc.wait()
                    self._proc = None
                    if self._cancel.is_set() or rc == 2:
                        self._emit(("cancelled", "synth"))
                    elif rc == 0:
                        self._emit(("synth_done", str(paths["mp3"]), str(paths["folder"])))
                    else:
                        self._emit(("error", f"合成失败（退出码 {rc}），详见 {paths['log']}"))
                except Exception as e:
                    self._proc = None
                    traceback.print_exc()
                    self._emit(("error", f"合成出错：{type(e).__name__}: {e}"))

            threading.Thread(target=work, daemon=True, name="tts-synth").start()

        # ---------------------------------------------------------- events
        def _handle_event(self, ev: tuple) -> None:
            kind = ev[0]
            if kind == "log":
                self._log(str(ev[1]))
            elif kind == "models":
                names = list(ev[1] or [])
                chosen = resolve_novel_tts_ollama_model_choice(names)
                values = names or [chosen or DEFAULT_OLLAMA_MODEL]
                if self._model_combo is not None:
                    self._model_combo["values"] = values
                self.model_var.set(chosen or DEFAULT_OLLAMA_MODEL)
            elif kind == "voices_refreshed":
                self._remember_role_choices()
                self._reload_voices()
                self._rerender_roles()
            elif kind == "analyzed":
                _, script, then_synth, text = ev
                self._apply_script(script, text)
                self.progress_var.set(100.0)
                self.progress_text_var.set("角色分析完成")
                self.app._set_status("小说朗读：角色分析完成")
                if then_synth and not self._cancel.is_set():
                    self._set_busy(False)
                    self._run_synth()
                else:
                    self._set_busy(False)
            elif kind == "progress":
                info = ev[1] or {}
                pct = float(info.get("percent") or 0.0)
                self.progress_var.set(pct)
                msg = info.get("message") or ""
                if info.get("total"):
                    msg = f"{info.get('done', 0)}/{info['total']}  {msg}"
                if msg:
                    self.progress_text_var.set(msg[:80])
                status = info.get("status")
                if status == "done":
                    # final event still comes as synth_done; just keep bar full
                    self.progress_var.set(100.0)
            elif kind == "synth_done":
                _, mp3, folder = ev
                self._set_busy(False)
                self.progress_var.set(100.0)
                self.progress_text_var.set("合成完成")
                self._log(f"完成 → {mp3}")
                self.app._set_status(f"小说朗读完成：{mp3}")
                try:
                    if messagebox.askyesno("合成完成", f"已保存：\n{mp3}\n\n打开所在文件夹吗？", parent=self):
                        open_folder_in_explorer(Path(folder))
                except Exception:
                    pass
            elif kind == "cancelled":
                self._set_busy(False)
                self.progress_text_var.set("已取消")
                self._log("已取消。已合成的片段会保留，下次可续跑。")
                self.app._set_status("小说朗读已取消")
            elif kind == "error":
                self._set_busy(False)
                msg = str(ev[1])
                self.progress_text_var.set("失败")
                self._log(msg)
                self.app._set_status(msg)
                messagebox.showerror("小说朗读失败", msg, parent=self)

    return NovelTtsPanel


# Instantiated after bind() so ToolPanel is the real base class.
NovelTtsPanel = None  # replaced by init_panel()


def init_panel():
    global NovelTtsPanel
    NovelTtsPanel = _make_panel_class()
    return NovelTtsPanel
