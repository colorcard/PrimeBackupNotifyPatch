from mcdreforged.api.utils import Serializable

from .notification_config import NotificationConfig


class PatchConfig(Serializable):
	"""Config for the monkeypatch plugin.

	This is intentionally separated from PrimeBackup's own config file, because a true
	in-place schema injection before PrimeBackup loads is not reliably enforceable via
	MCDR's dependency system.
	"""

	notification: NotificationConfig = NotificationConfig()
	patch_tasks: bool = True
	patch_commands: bool = True
