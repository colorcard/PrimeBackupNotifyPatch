from __future__ import annotations

import time
from typing import Optional

from mcdreforged.api.all import PluginServerInterface

from .config import PatchConfig
from .notification_config import NotificationConfig
from . import notify_utils
from .patcher import apply_all


_config: Optional[PatchConfig] = None


def on_load(server: PluginServerInterface, prev):
	global _config
	_config = server.load_config_simple(target_class=PatchConfig, failure_policy='raise')

	# Initialize runtime references for notification sending
	notify_utils.init_runtime(server, _config.notification)

	# Apply patches once PrimeBackup has finished constructing its command tree.
	# We retry for a short period because PrimeBackup does heavy init in a background thread.
	def try_apply(deadline_ts: float):
		try:
			apply_all(server, patch_tasks=_config.patch_tasks, patch_commands=_config.patch_commands)
		except Exception as e:
			server.logger.exception(f'prime_backup_notify_patch apply failed: {e}')
			return

		# Commands patch may fail early if command_manager/root not ready; retry until deadline.
		from prime_backup.mcdr import mcdr_entrypoint as pb
		cm = getattr(pb, 'command_manager', None)
		ready = bool(getattr(cm, '_prime_backup_notify_patch_test_cmd', False)) if cm is not None else False
		if _config.patch_commands and not ready and time.time() < deadline_ts:
			server.schedule_task(lambda: try_apply(deadline_ts))

	deadline = time.time() + 15.0
	server.schedule_task(lambda: try_apply(deadline))
