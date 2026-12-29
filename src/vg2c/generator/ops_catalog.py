"""Standalone operations. Each function travels with its own runtime imports."""


def copy_files(destination, *patterns, move=False):
    import shutil

    destination.mkdir(parents=True, exist_ok=True)
    for pattern in patterns:
        for item in pattern.parent.glob(pattern.name):
            target = destination / item.name
            if move:
                shutil.move(item, target)
            elif item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)


def deliver(destination, filename, frame, columns=None):
    destination.mkdir(parents=True, exist_ok=True)
    if columns is not None:
        frame = frame.reindex(columns=columns.split(",")).drop_duplicates()
    frame.to_csv(destination / filename, index=False)


def delete_files(*patterns):
    for pattern in patterns:
        for item in pattern.parent.glob(pattern.name):
            item.unlink(missing_ok=True)


def zip_files(destination, *sources, exact=False):
    """Accept path patterns or (archive name, DataFrame) pairs held in memory."""
    from zipfile import ZIP_DEFLATED, ZipFile

    with ZipFile(destination, "w", ZIP_DEFLATED) as archive:
        for source in sources:
            if isinstance(source, tuple):
                name, frame = source
                archive.writestr(name, frame.to_csv(index=False))
            elif exact:
                archive.write(source, source.name)
            else:
                for item in source.parent.glob(source.name):
                    archive.write(item, item.name)
    return destination


def unzip(source, destination):
    from zipfile import ZipFile

    with ZipFile(source) as archive:
        archive.extractall(destination)


def wait_file(path, seconds):
    import time

    for _ in range(seconds):
        if path.exists():
            return
        time.sleep(1)
    raise TimeoutError("Input file did not arrive")


def smart_append(path, old, new, *, history=False):
    import pandas as pd

    if history and not old.empty:
        new = new.rename(columns={new.columns[0]: old.columns[0]})
    combined = pd.concat([old, new]).drop_duplicates()
    combined.to_csv(path, index=False)
    return combined


def html_report(title, intro, *frames):
    from jinja2 import Template

    template = Template("<h2>{{ title | e }}</h2><p>{{ intro | e }}</p>{{ tables }}")
    tables = "".join(frame.to_html(index=False) for frame in frames)
    return template.render(title=title, intro=intro, tables=tables)


def mail(title, content, recipients, attachment=None):
    from datasyncx.utils.send_mail import send_msg

    extra = {"file": str(attachment)} if attachment else {}
    send_msg(mail_title=title, mail_content=content, receiver=recipients, format_="html", **extra)
