"""Track Windows process identities independently of the source picker widgets."""
import os

from windows_apps import AudioTarget, running_audio_apps


class AudioSources:
    def __init__(self, saved):
        self.targets = {}
        self.settings = {'enabled': False, 'mode': 'none', 'programs': []}
        if isinstance(saved, dict):
            self.settings['enabled'] = saved.get('enabled') is True
            if saved.get('mode') in ('all', 'processes') and isinstance(saved.get('programs', []), list):
                self.settings['mode'] = saved['mode']
                self.settings['programs'] = saved.get('programs', [])

    @property
    def capture_all(self):
        return self.settings['mode'] == 'all'

    def restore(self):
        if self.settings['mode'] != 'processes' or not self.settings['programs']:
            return
        try:
            apps = running_audio_apps()
        except OSError:
            return
        matched, _unavailable = self.match(apps)
        for pid, app in matched.items():
            try:
                self.targets[pid] = AudioTarget(app)
            except OSError:
                continue

    def match(self, apps):
        programs = self.settings['programs']
        matched = {}
        unavailable = []
        if self.settings['mode'] != 'processes' or not isinstance(programs, list):
            return matched, unavailable

        by_identity = {}
        for program in programs:
            if not isinstance(program, dict):
                continue
            path = program.get('path')
            exe = program.get('executable')
            if isinstance(path, str) and path:
                identity = ('path', os.path.normcase(path))
            elif isinstance(exe, str) and exe:
                identity = ('name', exe.casefold())
            else:
                continue
            by_identity.setdefault(identity, []).append(program)

        for (kind, identity), group in by_identity.items():
            candidates = [app for app in apps if (
                os.path.normcase(app.executable_path) if kind == 'path' else app.executable.casefold()
            ) == identity]
            for program in group:
                matches = candidates
                if (len(candidates) > 1 or len(group) > 1) and program.get('title'):
                    matches = [app for app in candidates if app.title == program['title']]
                if len(matches) == 1 and matches[0].pid not in matched:
                    matched[matches[0].pid] = matches[0]
                else:
                    unavailable.append(program)
        return matched, unavailable

    def select(self, capture_all, apps, unavailable):
        previous = self.targets
        targets = {}
        failures = []
        chosen_apps = () if capture_all else apps
        for app in chosen_apps:
            target = previous.get(app.pid)
            if target is not None and target.alive and target.app.created == app.created:
                target.app = app
                targets[app.pid] = target
                continue
            try:
                targets[app.pid] = AudioTarget(app)
            except OSError as error:
                failures.append(f'{app.executable} · {error}')
        self.targets = targets
        programs = [{'executable': app.executable, 'path': app.executable_path, 'title': app.title}
                    for app in chosen_apps]
        if not capture_all:
            programs.extend(unavailable)
        mode = 'all' if capture_all else ('processes' if programs else 'none')
        self.settings['mode'] = mode
        self.settings['programs'] = programs
        for pid, target in previous.items():
            if targets.get(pid) is not target:
                target.close()
        return failures

    def process_ids(self):
        if self.capture_all:
            return (None,)
        running = {pid: target.app for pid, target in self.targets.items() if target.alive}
        return tuple(pid for pid, app in running.items()
                     if not any(parent in running and running[parent].created <= app.created
                                for parent in app.ancestors))

    def close(self):
        for target in self.targets.values():
            target.close()
        self.targets.clear()
