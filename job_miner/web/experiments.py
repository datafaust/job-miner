"""Small signed-form labeling flow over existing frozen experiment artifacts."""
import shlex

from flask import abort, redirect, render_template, request, url_for
from itsdangerous import BadSignature, SignatureExpired

from job_tools import fit_labeling as samples
from job_miner.paths import PROJECT_DIR


def register(app, signer):
    def read(name):
        try:
            samples.directory(name)
        except ValueError:
            abort(404)
        try:
            return samples.load(name)
        except (OSError, ValueError, KeyError, TypeError) as error:
            abort(400, f'Could not open experiment: {error}')

    @app.get('/experiments')
    def experiments():
        entries, errors = [], []
        if samples.ROOT.is_dir():
            for path in sorted(samples.ROOT.iterdir(), reverse=True):
                if path.is_dir():
                    try:
                        entries.append(samples.load(path.name))
                    except (OSError, ValueError, KeyError, TypeError):
                        errors.append(path.name)
        return render_template('experiments.html', experiments=entries, errors=errors)

    @app.get('/experiments/<name>')
    def experiment_label(name):
        sample = read(name)
        if 'job' not in request.args:
            index = samples.next_unlabeled(sample)
        else:
            try:
                index = int(request.args['job']) - 1
                if not 0 <= index < sample['total']:
                    raise ValueError
            except ValueError:
                abort(400, 'Choose a job number in this sample.')
        output = PROJECT_DIR / 'generated_experiments/fit_labeled' / f'{name}-evaluation'
        prepare = ('.venv/bin/python -m experiments.fit_labeled.run --sample-dir ' +
                   shlex.quote(str(sample['path'])) + ' --labels ' +
                   shlex.quote(str(sample['path'] / 'labels.json')) + ' --output ' + shlex.quote(str(output)))
        execute = ('.venv/bin/python -m experiments.fit_labeled.run --run-dir ' +
                   shlex.quote(str(output)) + ' --execute')
        job = sample['jobs'][index] if index is not None else None
        token = signer.dumps(dict(experiment=name, job_key=job['job_key'],
                                  posting_hash=job['posting_sha256'])) if job else None
        skip = samples.next_unlabeled(sample, index) if index is not None else None
        if job and skip == index:
            skip = (index + 1) % sample['total']
        return render_template('experiment_label.html', sample=sample, job=job, index=index,
            token=token, skip=(skip if skip is not None else (index + 1) % sample['total']) if job else None,
            choices=list(zip(samples.LABELS, samples.LABEL_NAMES)), prepare_command=prepare,
            execute_command=execute)

    @app.post('/experiments/<name>/labels')
    def experiment_save_label(name):
        read(name)
        key = request.form.get('job_key', '')
        try:
            signed = signer.loads(request.form.get('token', ''), max_age=3600)
            if signed.get('experiment') != name or signed.get('job_key') != key:
                abort(400, 'Label form does not match this experiment and job.')
            sample = samples.save_label(name, key, request.form.get('label', ''), signed['posting_hash'])
        except (BadSignature, SignatureExpired):
            abort(400, 'Reload the experiment and try again.')
        except (OSError, ValueError, KeyError, TypeError) as error:
            abort(400, str(error))
        current = next(i for i, j in enumerate(sample['jobs']) if j['job_key'] == key)
        following = samples.next_unlabeled(sample, current)
        return redirect(url_for('experiment_label', name=name,
                                **({'job': following + 1} if following is not None else {})))
