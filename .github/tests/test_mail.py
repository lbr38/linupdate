"""Unit tests for the report sent by mail"""

from pathlib import Path
from types import SimpleNamespace

from src.controllers import mail as mail_module
from src.controllers.mail import Mail

ROOT = Path(__file__).resolve().parents[2]


def test_log_cut_in_the_middle_of_a_character(monkeypatch, tmp_path) -> None:
    """The report is sent whatever the log contains, e.g. if its end could not be written on a full disk"""
    messages = []
    config = SimpleNamespace(
        get_mail_enabled=lambda: True,
        get_mail_recipient=lambda: ['admin@example.com'],
        get_mail_smtp_host=lambda: 'localhost',
        get_mail_smtp_port=lambda: 25,
        get_hostname=lambda: 'host.example.com'
    )
    monkeypatch.setattr(mail_module, 'Config', lambda: config)
    monkeypatch.setattr(mail_module.smtplib, 'SMTP', lambda host, port: SimpleNamespace(send_message=messages.append, quit=lambda: None))
    # Template of the repository
    # pylint: disable=consider-using-with, unspecified-encoding
    monkeypatch.setattr(mail_module, 'open', lambda path, *args, **options: open(str(path).replace('/opt/linupdate', str(ROOT)), *args, **options), raising=False)

    log = tmp_path / 'linupdate.log'
    log.write_bytes('✔ nginx updated successfully.\n✔'.encode()[:-1])
    Mail().send('Packages update failed', 'See report below or attached file.', str(log))

    attachment = next(messages[0].iter_attachments())
    assert attachment.get_filename() == 'linupdate.log'
    assert attachment.get_payload(decode=True).decode('utf-8') == '✔ nginx updated successfully.\n\ufffd'
