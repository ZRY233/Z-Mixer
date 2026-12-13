from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tkinter as tk
from tkinter import ttk
from unittest import TestCase

from audio_directory import DirectoryWatcher
from preset_grid import PresetGrid
from ui_theme import setup_styles


class PresetGridTests(TestCase):
    def setUp(self):
        root = self.root = tk.Tk()
        self.addCleanup(root.destroy)
        root.attributes('-alpha', 0)
        root.geometry('850x250')
        setup_styles(root, False)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        self.stopped = []
        grid = self.grid = PresetGrid(root, on_play=lambda: None, on_selection=lambda: None,
                                     on_stop=self.stopped.append)
        grid.grid(row=1, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(root)
        grid.set_scrollbar(scroll)
        scroll.grid(row=1, column=1, sticky='ns')
        grid.set_entries(((f'文件{i}.wav', 'C:/audio') for i in range(2500)), 0)
        root.update()

    def test_scroll_and_select_offscreen_playing_entry(self):
        grid = self.grid
        for compact in (False, True):
            grid.set_compact(compact)
            grid.select(0)
            self.root.update()
            self.assertLess(len(grid.find_all()), 500)
            self.assertFalse(grid.find_withtag('name2499'))
            grid.set_progress({2499: .5})
            grid.select(2499)
            self.root.update()
            self.assertTrue(grid.find_withtag('name2499'))
            left, top, right, bottom = grid.coords('progress2499')
            self.assertAlmostEqual(right - left, grid.cell_width / 2, delta=1)
            grid.event_generate('<Button-3>', x=int(left) + 8, y=int(top - grid.canvasy(0)) + 8)
            self.assertEqual(self.stopped[-1], 2499)
            grid.set_progress({})
            grid.yview_moveto(0.5)
            self.root.update()
            self.assertFalse(grid.find_withtag('name2499'))
            self.assertTrue(grid.find_withtag(f'name{grid._index_at(10, 10)}'))

    def test_resize_theme_and_shrinking_list(self):
        grid = self.grid
        grid.set_compact(True)
        grid.select(2499)
        self.root.update()
        self.root.geometry('1200x420')
        setup_styles(self.root, True)
        self.root.update()
        self.assertTrue(grid.find_withtag('name2499'))
        grid.set_entries([('新文件.wav', 'C:/audio')], 0)
        self.root.update()
        self.assertEqual(grid.yview(), (0., 1.))
        self.assertTrue(grid.find_withtag('name0'))
        self.assertEqual(grid._index_at(10, 10), 0)


class DirectoryWatcherTests(TestCase):
    def wait_for_change(self, watcher):
        deadline = monotonic() + 2
        while not watcher.changed(monotonic()):
            self.assertLess(monotonic(), deadline)
            sleep(.01)

    def test_add_rename_remove_and_missing_directory(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / 'audio'
            watcher = DirectoryWatcher(directory)
            try:
                self.assertFalse(watcher.changed(monotonic()))
                directory.mkdir()
                self.wait_for_change(watcher)
                self.assertTrue(watcher.handle)
                self.assertFalse(watcher.changed(monotonic()))
                first = directory / 'a.wav'
                second = directory / 'b.wav'
                for operation in (first.touch, lambda: first.rename(second), second.unlink):
                    operation()
                    self.wait_for_change(watcher)
                directory.rename(directory.with_name('old'))
                directory.mkdir()
                self.wait_for_change(watcher)
                first.touch()
                self.wait_for_change(watcher)
            finally:
                watcher.close()
