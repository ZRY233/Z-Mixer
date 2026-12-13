import tkinter as tk
from tkinter import font, ttk


class PresetGrid(tk.Canvas):
    def __init__(self, parent, *, on_selection, on_play, on_stop):
        style = ttk.Style(parent)
        super().__init__(parent, width=1, borderwidth=0, highlightthickness=1, takefocus=True)
        self.text_font = font.Font(root=self, font=style.lookup('Treeview', 'font') or 'TkDefaultFont')
        self.playing_font = self.text_font.copy()
        self.playing_font.configure(weight='bold')
        self.heading_font = font.Font(root=self, font=style.lookup('Treeview.Heading', 'font'))
        self.header = tk.Canvas(parent, width=1, height=self.heading_font.metrics('linespace') + 8,
                                borderwidth=0, highlightthickness=0)
        self.header.grid(row=0, column=0, sticky='ew')
        self.header.bind('<Configure>', self._schedule_draw)
        self.header.bind('<Motion>', self._header_cursor)
        self.header.bind('<Button-1>', self._start_column_resize)
        self.header.bind('<B1-Motion>', self._resize_columns)
        self.row_height = self.text_font.metrics('linespace') + 4
        self.minimum_cell_width = self.text_font.measure('0') * 20 + 16
        self.configure(height=self.row_height * 4, yscrollincrement=self.row_height)
        self.entries = ()
        self.progress = {}
        self.progress_widths = {}
        self.compact = False
        self.file_column_ratio = 245 / 705
        self.resizing_column = False
        self.index = None
        self.hovered = None
        self.pointer = None
        self.columns = 1
        self.cell_width = 1
        self._visible = range(0)
        self._draw_job = None
        self._layout_dirty = False
        self._reveal_selection = False
        self._scrollbar = None
        self.configure(yscrollcommand=self._scrolled)
        self.on_selection = on_selection
        self.on_play = on_play
        self.on_stop = on_stop
        self._refresh_colors()
        self.bind('<<ThemeChanged>>', self._refresh_colors)
        self.bind('<Configure>', self._schedule_draw)
        self.bind('<Motion>', self._mouse_moved)
        self.bind('<Leave>', self._mouse_left)
        self.bind('<Button-1>', self._click)
        self.bind('<Double-1>', self._double_click)
        self.bind('<Button-3>', self._right_click)
        self.bind('<MouseWheel>', self._wheel)
        self.bind('<KeyPress>', self._key)

    def _refresh_colors(self, _event=None):
        style = ttk.Style(self)
        self.background = style.lookup('Treeview', 'background')
        self.text_color = style.lookup('Treeview', 'foreground')
        self.selected_color = style.lookup('Treeview', 'background', ('selected',))
        self.hover_color = style.lookup('PresetRow', 'background', ('active',))
        self.selected_hover_color = style.lookup('PresetRow', 'background', ('selected', 'active'))
        self.progress_color = style.lookup('PresetProgress', 'background')
        self.selected_progress_color = style.lookup('PresetProgress', 'background', ('selected',))
        self.heading_color = style.lookup('Treeview.Heading', 'background')
        self.border = style.lookup('Treeview', 'bordercolor')
        self.configure(background=self.background, highlightbackground=self.border,
                       highlightcolor=style.lookup('TButton', 'focuscolor'))
        self._schedule_draw()

    def set_scrollbar(self, scrollbar):
        self._scrollbar = scrollbar
        scrollbar.configure(command=self.yview)

    def _scrolled(self, first, last):
        if self._scrollbar is not None:
            self._scrollbar.set(first, last)
        self._schedule_draw(layout=False)

    def _schedule_draw(self, _event=None, *, layout=True, reveal=False):
        self._layout_dirty |= layout
        self._reveal_selection |= reveal
        if self._draw_job is None:
            self._draw_job = self.after_idle(self._draw)

    def set_entries(self, entries, selected):
        self.entries = tuple(entries)
        self.index = selected
        self.progress = {}
        self._schedule_draw(reveal=True)

    def set_compact(self, compact):
        self.compact = compact
        if compact:
            self.header.grid_remove()
        else:
            self.header.grid()
        self._schedule_draw(reveal=True)

    def set_progress(self, progress):
        previous = self.progress
        self.progress = progress
        for index in previous.keys() ^ progress.keys():
            if index not in self._visible:
                continue
            name, folder = self.entries[index]
            self.itemconfigure(f'name{index}', **self._text_options(index, name, self._name_width()))
            if not self.compact:
                self.itemconfigure(f'folder{index}', **self._text_options(index, folder, self.cell_width - self._name_width()))
        for index in previous.keys() | progress.keys():
            if index in self._visible:
                self._draw_progress(index)

    def select(self, index):
        previous = self.index
        self.index = index
        if previous is not None:
            self.itemconfigure(f'cell{previous}', fill=self._cell_color(previous))
            self.itemconfigure(f'progress{previous}', fill=self.progress_color)
        if index is not None:
            self.itemconfigure(f'cell{index}', fill=self._cell_color(index))
            self.itemconfigure(f'progress{index}', fill=self.selected_progress_color)
            self.see_selection()

    def see_selection(self):
        if self.index is None:
            return
        top = self.index // self.columns * self.row_height
        view_top = self.canvasy(1)
        visible = max(self.row_height, self.winfo_height() - 2)
        total = ((len(self.entries) + self.columns - 1) // self.columns) * self.row_height
        if top < view_top:
            self.yview_moveto(top / total)
        elif top + self.row_height > view_top + visible:
            self.yview_moveto((top + self.row_height - visible) / total)
        self._update_hover()

    def _cell_color(self, index):
        if index == self.index:
            return self.selected_hover_color if index == self.hovered else self.selected_color
        return self.hover_color if index == self.hovered else self.background

    def _mouse_moved(self, event):
        self.pointer = (event.x, event.y)
        self._update_hover()

    def _mouse_left(self, _event):
        self.pointer = None
        self._update_hover()

    def _update_hover(self):
        index = self._index_at(*self.pointer) if self.pointer is not None else None
        previous = self.hovered
        if previous != index:
            self.hovered = index
            if previous is not None:
                self.itemconfigure(f'cell{previous}', fill=self._cell_color(previous))
            if index is not None:
                self.itemconfigure(f'cell{index}', fill=self._cell_color(index))

    def _draw(self):
        self._draw_job = None
        width = self.winfo_width() - 2
        if width < 1:
            return
        layout = self._layout_dirty
        if layout:
            self._layout_dirty = False
            previous_columns = self.columns
            self.columns = max(1, width // self.minimum_cell_width) if self.compact else 1
            self.cell_width = width / self.columns
            self._fit_scroll_region(width)
            if self._reveal_selection or self.columns != previous_columns:
                self.see_selection()
            self._reveal_selection = False
            self._draw_header()
        self._update_hover()
        # Keep one extra row at either edge, independent of the number of presets.
        first = max(0, int(self.canvasy(1) // self.row_height) - 1)
        last = int(self.canvasy(self.winfo_height()) // self.row_height) + 2
        visible = range(first * self.columns, min(last * self.columns, len(self.entries)))
        if not layout and visible == self._visible:
            return
        self._visible = visible
        self.delete('all')
        self.progress_widths.clear()
        for index in visible:
            name, folder = self.entries[index]
            row, column = divmod(index, self.columns)
            left, top = column * self.cell_width, row * self.row_height
            right, bottom = left + self.cell_width, top + self.row_height
            self.create_rectangle(left, top, right, bottom, outline='', tags=(f'cell{index}',),
                                  fill=self._cell_color(index))
            self.create_rectangle(left, top, left, bottom - 1, outline='', tags=(f'progress{index}',),
                                  fill=self.selected_progress_color if index == self.index else self.progress_color)
            if index in self.progress:
                self._draw_progress(index)
            self.create_line(left, bottom - 1, right, bottom - 1, fill=self.border)
            self.create_text(left + 7, top + self.row_height / 2, anchor='w', tags=(f'name{index}',),
                             fill=self.text_color, **self._text_options(index, name, self._name_width()))
            if not self.compact:
                split = left + self._name_width()
                self.create_text(split + 7, top + self.row_height / 2, anchor='w', tags=(f'folder{index}',),
                                 fill=self.text_color,
                                 **self._text_options(index, folder, self.cell_width - self._name_width()))

    def _fit_scroll_region(self, width):
        rows = (len(self.entries) + self.columns - 1) // self.columns
        content_height = rows * self.row_height
        visible_height = max(1, self.winfo_height() - 2)
        fits = content_height <= visible_height
        self.configure(scrollregion=(0, 0, width, max(content_height, visible_height)),
                       yscrollincrement=0 if fits else self.row_height)
        if fits:
            self.yview_moveto(0)

    def _name_width(self):
        return self.cell_width if self.compact else self._split(self.cell_width)

    def _split(self, width):
        minimum = min(width / 3, self.minimum_cell_width / 2)
        return max(minimum, min(width - minimum, width * self.file_column_ratio))

    def _draw_header(self, _event=None):
        if self.compact or not self.header.winfo_exists():
            return
        canvas = self.header
        width, height = canvas.winfo_width(), canvas.winfo_height()
        split = 1 + self._split(width - 2)
        canvas.configure(background=self.heading_color)
        canvas.delete('all')
        canvas.create_rectangle(0, 0, width - 1, height, outline=self.border)
        canvas.create_line(split, 0, split, height, fill=self.border)
        for x, label in ((8, '文件名'), (split + 7, '所在目录')):
            canvas.create_text(x, height / 2, anchor='w', text=label, font=self.heading_font, fill=self.text_color)

    def _near_divider(self, x):
        return abs(x - (1 + self._split(self.header.winfo_width() - 2))) <= 6

    def _header_cursor(self, event):
        self.header.configure(cursor='sb_h_double_arrow' if self._near_divider(event.x) else '')

    def _start_column_resize(self, event):
        self.resizing_column = self._near_divider(event.x)

    def _resize_columns(self, event):
        if self.resizing_column:
            width = max(1, self.header.winfo_width() - 2)
            self.file_column_ratio = max(0.0, min(1.0, (event.x - 1) / width))
            self._schedule_draw()

    def _draw_progress(self, index):
        pixels = round(self.cell_width * self.progress.get(index, 0))
        if pixels == self.progress_widths.get(index, 0):
            return
        self.progress_widths[index] = pixels
        row, column = divmod(index, self.columns)
        left, top = column * self.cell_width, row * self.row_height
        self.coords(f'progress{index}', left, top, left + pixels, top + self.row_height - 1)

    def _text_options(self, index, text, width):
        text_font = self.playing_font if index in self.progress else self.text_font
        return {'font': text_font, 'text': self._fit_name(text, width - 14, text_font)}

    @staticmethod
    def _fit_name(name, width, text_font):
        if text_font.measure(name) <= width:
            return name
        low, high = 0, len(name)
        while low < high:
            middle = (low + high + 1) // 2
            if text_font.measure(name[:middle] + '…') <= width:
                low = middle
            else:
                high = middle - 1
        return name[:low] + '…'

    def _index_at(self, x, y):
        if not (1 <= x < self.winfo_width() - 1 and 1 <= y < self.winfo_height() - 1):
            return None
        column = int(self.canvasx(x) // self.cell_width)
        row = int(self.canvasy(y) // self.row_height)
        index = row * self.columns + column
        if 0 <= column < self.columns and 0 <= index < len(self.entries):
            return index
        return None

    def _click(self, event):
        index = self._index_at(event.x, event.y)
        if index is not None:
            self.focus_set()
            self.select(index)
            self.on_selection()
            return True
        return False

    def _double_click(self, event):
        if self._click(event):
            self.on_play()

    def _right_click(self, event):
        index = self._index_at(event.x, event.y)
        if index is not None:
            self.on_stop(index)
            return 'break'

    def _wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            self.yview_scroll(steps if event.delta < 0 else -steps, 'units')
            self._mouse_moved(event)
        return 'break'

    def _key(self, event):
        if not self.entries:
            return
        if event.keysym == 'Return':
            self.on_play()
            return 'break'
        shifts = {'Left': -1, 'Right': 1, 'Up': -self.columns, 'Down': self.columns,
                  'Home': -len(self.entries), 'End': len(self.entries)}
        if event.keysym in shifts:
            index = (self.index or 0) + shifts[event.keysym]
            self.select(max(0, min(len(self.entries) - 1, index)))
            self.on_selection()
            return 'break'
