from pathlib import PureWindowsPath
import tkinter as tk
from tkinter import font, ttk

from process_activity import VisibleProcessActivity


class ProcessPicker(tk.Toplevel):
    def __init__(self, anchor, apps, selected_pids, capture_all, on_apply, *, unavailable=()):
        super().__init__(anchor.winfo_toplevel())
        self.withdraw()
        self.transient(anchor.winfo_toplevel())
        self.overrideredirect(True)
        self.bind('<Escape>', lambda _event: self.destroy())
        self.bind('<ButtonPress-1>', self._dismiss_outside)
        self.capture_all = tk.BooleanVar(master=self, value=capture_all)
        self.choices = [(app, tk.BooleanVar(master=self, value=app.pid in selected_pids)) for app in apps]
        self.unavailable = [(program, tk.BooleanVar(master=self, value=True)) for program in unavailable]

        panel = ttk.Frame(self, style='Card.TFrame', padding=8)
        panel.pack(fill='both', expand=True)
        all_button = ttk.Checkbutton(panel, text='全部', variable=self.capture_all, command=self._choose_all)
        all_button.pack(anchor='w', pady=(0, 5))

        body = ttk.Frame(panel)
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(body, width=1, height=1, highlightthickness=0,
                                background=ttk.Style(self).lookup('TFrame', 'background'))
        self.canvas.bind('<<ThemeChanged>>', self._refresh_canvas_background)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(body, orient='vertical', command=self.canvas.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.canvas.configure(yscrollcommand=scrollbar.set)
        rows = ttk.Frame(self.canvas)
        content = self.canvas.create_window((0, 0), window=rows, anchor='nw')
        rows.bind('<Configure>', lambda _event: self.canvas.configure(scrollregion=self.canvas.bbox(content)))
        self.canvas.bind('<Configure>', lambda event: self.canvas.itemconfigure(content, width=event.width))
        self.bind('<MouseWheel>', self._scroll)
        markers = {app.pid: self._add_process_row(rows, app.label, selected) for app, selected in self.choices}
        for program, selected in self.unavailable:
            name = program.get('executable') or PureWindowsPath(program['path']).name
            title = program.get('title')
            description = f' · {title[:72]}' if isinstance(title, str) and title else ''
            self._add_process_row(rows, f'{name} · 未匹配{description}', selected)

        footer = ttk.Frame(panel)
        footer.pack(fill='x', pady=(7, 0))
        ttk.Button(footer, text='应用', command=lambda: self._apply(on_apply)).pack(side='right')
        ttk.Button(footer, text='取消', command=self.destroy).pack(side='right', padx=(0, 6))

        self.update_idletasks()
        screen_width, screen_height = anchor.winfo_screenwidth(), anchor.winfo_screenheight()
        text_font = font.Font(root=self, font=ttk.Style(self).lookup('TCheckbutton', 'font'))
        row_height = all_button.winfo_reqheight() + 1
        width_limit = min(screen_width - 40, text_font.measure('0') * 60)
        width = max(anchor.winfo_width(), min(width_limit, rows.winfo_reqwidth()))
        top, bottom = anchor.winfo_rooty(), anchor.winfo_rooty() + anchor.winfo_height()
        available = max(top, screen_height - bottom) - 20
        panel_chrome = self.winfo_reqheight() - self.canvas.winfo_reqheight()
        height = min(max(rows.winfo_reqheight(), row_height), row_height * 22, max(row_height, available - panel_chrome))
        self.canvas.configure(width=width, height=height, yscrollincrement=row_height)
        self.update_idletasks()
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        x = max(8, min(anchor.winfo_rootx() + anchor.winfo_width() - width, screen_width - width - 8))
        y = bottom if bottom + height <= screen_height - 8 else max(8, top - height)
        self.geometry(f'+{x}+{y}')
        self.deiconify()
        self.lift()
        self.grab_set()
        all_button.focus_set()
        if markers:
            VisibleProcessActivity(self, markers)

    def _add_process_row(self, rows, text, selected):
        row = ttk.Frame(rows)
        row.pack(fill='x', pady=(0, 1))
        row.columnconfigure(0, weight=1)
        choice = ttk.Checkbutton(row, text=text, variable=selected, command=self._choose_process)
        choice.grid(row=0, column=0, sticky='ew')
        choice.bind('<FocusIn>', lambda _event: self._see_focused_row(row))
        marker = ttk.Label(row, width=2, anchor='center', style='AudioActivity.TLabel')
        marker.grid(row=0, column=1, sticky='e')
        return marker

    def _refresh_canvas_background(self, _event):
        self.canvas.configure(background=ttk.Style(self).lookup('TFrame', 'background'))

    def _choose_all(self):
        if self.capture_all.get():
            for _item, selected in self.choices + self.unavailable:
                selected.set(False)

    def _choose_process(self):
        self.capture_all.set(False)

    def _apply(self, on_apply):
        capture_all = self.capture_all.get()
        selected = tuple(app for app, checked in self.choices if checked.get())
        retained = tuple(program for program, checked in self.unavailable if checked.get())
        self.destroy()
        on_apply(capture_all, selected, retained)

    def _dismiss_outside(self, event):
        x, y = self.winfo_rootx(), self.winfo_rooty()
        if not (x <= event.x_root < x + self.winfo_width() and y <= event.y_root < y + self.winfo_height()):
            self.destroy()

    def _scroll(self, event):
        if event.delta:
            rows = max(1, abs(event.delta) // 120) * 3
            self.canvas.yview_scroll(rows if event.delta < 0 else -rows, 'units')
        return 'break'

    def _see_focused_row(self, row):
        top = row.winfo_y()
        bottom = top + row.winfo_height()
        visible_top = self.canvas.canvasy(0)
        height = self.canvas.winfo_height()
        total_height = row.master.winfo_height()
        if top < visible_top:
            self.canvas.yview_moveto(top / total_height)
        elif bottom > visible_top + height:
            self.canvas.yview_moveto((bottom - height) / total_height)
