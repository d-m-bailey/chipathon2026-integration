"""Isolated audit workers with ordered output and a separate progress channel."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import json
import os
from pathlib import Path
import multiprocessing
import tempfile
import threading


def _capture_project(kwargs, log):
    from .gds_project_audit import row_for_project
    with Path(log).open('w', encoding='utf-8') as stream:
        with redirect_stdout(stream), redirect_stderr(stream):
            return row_for_project(**kwargs)


def audit_projects(projects, jobs, progress_fd=None):
    """Yield results and captured output in report order, regardless of finish order."""
    def event(**value):
        if progress_fd is not None:
            os.write(progress_fd, (json.dumps(value) + '\n').encode())

    with tempfile.TemporaryDirectory(prefix='chipathon-audit-') as directory:
        with ProcessPoolExecutor(max_workers=jobs, mp_context=multiprocessing.get_context('spawn')) as processes:
            def check(item):
                index, kwargs = item
                team = kwargs['record'].team
                worker = threading.get_ident()
                log = str(Path(directory) / f'{index}.log')
                event(team=team, status='auditing', worker=worker)
                result = processes.submit(_capture_project, kwargs, log).result()
                event(team=team, status='audit error' if result[2] else 'passed', worker=worker)
                return result, log
            with ThreadPoolExecutor(max_workers=jobs) as controllers:
                completed = list(controllers.map(check, enumerate(projects)))
        for result, log in completed:
            yield result, Path(log)


@contextmanager
def prepare_audit_progress(argv, config, values):
    """Display subprocess audit events without writing progress into its audit log."""
    from .gds_project_audit import parse_download_report
    from .staging_checks import Display
    teams = [record.team for record in parse_download_report(Path(values['download_audit_report']))
             if record.successful]
    jobs = config.get('_jobs', config.get('jobs', 4))
    argv = list(argv)
    explicit_jobs = next((arg.split('=', 1)[1] for arg in argv if arg.startswith('--jobs=')), None)
    if '--jobs' in argv:
        jobs = int(argv[argv.index('--jobs') + 1])
    elif explicit_jobs is not None:
        jobs = int(explicit_jobs)
    else:
        argv += ['--jobs', str(jobs)]
    if jobs < 1:
        raise ValueError('audit jobs must be positive')
    read_fd, write_fd = os.pipe()
    argv += ['--progress-fd', str(write_fd)]
    display = Display(teams, config.get('_progress', config.get('progress', 'auto')), jobs=jobs)
    failures = []
    def monitor():
        try:
            with os.fdopen(read_fd) as stream:
                for line in stream:
                    value = json.loads(line)
                    display.update(value['team'], value['status'], worker=value['worker'])
        except Exception as exc:
            failures.append(exc)
    thread = threading.Thread(target=monitor, daemon=True)
    display.start()
    thread.start()
    try:
        yield argv, {'pass_fds': (write_fd,)}
    finally:
        os.close(write_fd)
        thread.join()
        display.finish(show_results=False)
    if failures:
        raise failures[0]
