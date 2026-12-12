import tkinter as tk
from tkinter import font, ttk


class PresetGrid(tk.Canvas):
    def __init__(self, parent, *, height, on_selection, on_play):
        style = ttk.Style(parent)
        super().__init__(parent, height=height, width=1, borderwidth=0, highlightthickness=1, takefocus=True)
        self.text_font = font.Font(root=self, font=style.lookup('Treeview', 'font') or 'TkDefaultFont')
        self.row_height = self.text_font.metrics('linespace') + 4
        self.minimum_cell_width = self.text_font.measure('0') * 20 + 16
        self.configure(yscrollincrement=self.row_height)
        self.names = ()
        self.index = None
        self.columns = 1
        self.cell_width = 1
        self.drawn_width = 0
        self.on_selection = on_selection
        self.on_play = on_play
        self._refresh_colors()
        self.bind('<<ThemeChanged>>', self._refresh_colors)
        self.bind('<Configure>', self._draw)
        self.bind('<Button-1>', self._click)
        self.bind('<Double-1>', self._double_click)
        self.bind('<MouseWheel>', self._wheel)
        self.bind('<KeyPress>', self._key)

    def _refresh_colors(self, _event=None):
        style = ttk.Style(self)
        self.background = style.lookup('Treeview', 'background')
        self.text_color = style.lookup('Treeview', 'foreground')
        self.selected_color = style.lookup('Treeview', 'background', ('selected',))
        self.border = style.lookup('Treeview', 'bordercolor')
        self.configure(background=self.background, highlightbackground=self.border,
                       highlightcolor=style.lookup('TButton', 'focuscolor'))
        self._draw()

    def set_names(self, names, selected):
        self.names = tuple(names)
        self.index = selected
        self._draw()
        self.see_selection()

    def select(self, index):
        if self.index is not None:
            self.itemconfigure(f'cell{self.index}', fill=self.background)
        self.index = index
        if index is not None:
            self.itemconfigure(f'cell{index}', fill=self.selected_color)
            self.see_selection()

    def see_selection(self):
        if self.index is None:
            return
        top = self.index // self.columns * self.row_height
        view_top = self.canvasy(1)
        visible = max(self.row_height, self.winfo_height() - 2)
        total = ((len(self.names) + self.columns - 1) // self.columns) * self.row_height
        if top < view_top:
            self.yview_moveto(top / total)
        elif top + self.row_height > view_top + visible:
            self.yview_moveto((top + self.row_height - visible) / total)

    def _draw(self, event=None):
        width = self.winfo_width() - 2
        if width < 1 or (event is not None and width == self.drawn_width):
            return
        self.drawn_width = width
        previous_columns = self.columns
        self.columns = max(1, width // self.minimum_cell_width)
        self.cell_width = width / self.columns
        self.delete('all')
        rows = (len(self.names) + self.columns - 1) // self.columns
        self.configure(scrollregion=(0, 0, width, rows * self.row_height))
        for index, name in enumerate(self.names):
            row, column = divmod(index, self.columns)
            left, top = column * self.cell_width, row * self.row_height
            right, bottom = left + self.cell_width, top + self.row_height
            self.create_rectangle(left, top, right, bottom, outline='', tags=(f'cell{index}',),
                                  fill=self.selected_color if index == self.index else self.background)
            self.create_line(left, bottom - 1, right, bottom - 1, fill=self.border)
            self.create_text(left + 7, top + self.row_height / 2, anchor='w', font=self.text_font,
                             fill=self.text_color, text=self._fit_name(name, self.cell_width - 14))
        if self.columns != previous_columns:
            self.see_selection()

    def _fit_name(self, name, width):
        if self.text_font.measure(name) <= width:
            return name
        low, high = 0, len(name)
        while low < high:
            middle = (low + high + 1) // 2
            if self.text_font.measure(name[:middle] + '…') <= width:
                low = middle
            else:
                high = middle - 1
        return name[:low] + '…'

    def _click(self, event):
        column = int(self.canvasx(event.x) // self.cell_width)
        row = int(self.canvasy(event.y) // self.row_height)
        index = row * self.columns + column
        if 0 <= column < self.columns and 0 <= index < len(self.names):
            self.focus_set()
            self.select(index)
            self.on_selection()
            return True
        return False

    def _double_click(self, event):
        if self._click(event):
            self.on_play()

    def _wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            self.yview_scroll(steps if event.delta < 0 else -steps, 'units')
        return 'break'

    def _key(self, event):
        if not self.names:
            return
        if event.keysym == 'Return':
            self.on_play()
            return 'break'
        shifts = {'Left': -1, 'Right': 1, 'Up': -self.columns, 'Down': self.columns,
                  'Home': -len(self.names), 'End': len(self.names)}
        if event.keysym in shifts:
            index = (self.index or 0) + shifts[event.keysym]
            self.select(max(0, min(len(self.names) - 1, index)))
            self.on_selection()
            return 'break'
