import contextlib
import functools
import time
from typing import Optional, Any, List

from mcdreforged.api.all import PluginServerInterface, CommandSource, CommandContext, RText, RColor, Literal, Enumeration

from prime_backup.action.create_backup_action import CreateBackupAction
from prime_backup.action.export_backup_action_directory import ExportBackupToDirectoryAction
from prime_backup.action.get_backup_action import GetBackupAction
from prime_backup.action.list_backup_action import ListBackupAction
from prime_backup.types.backup_filter import BackupFilter
from prime_backup.types.backup_info import BackupInfo
from prime_backup.types.backup_tags import BackupTags, BackupTagName
from prime_backup.types.operator import Operator, PrimeBackupOperatorNames
from prime_backup.utils import backup_utils, log_utils
from prime_backup.utils.mcdr_utils import click_and_run, mkcmd, reply_message
from prime_backup.utils.timer import Timer
from prime_backup.mcdr.text_components import TextComponents

from .notification_event import NotificationEvent
from . import notify_utils


_PATCHED_FLAG = '_prime_backup_notify_patch_applied'


def _patch_create_backup_task():
	from prime_backup.mcdr.task.backup.create_backup_task import CreateBackupTask

	if getattr(CreateBackupTask.run, _PATCHED_FLAG, False):
		return

	orig_run = CreateBackupTask.run

	def run(self) -> Optional[int]:
		# Based on notify-dev implementation, but routed to patch plugin notify_utils
		self.broadcast(self.tr('start'))
		notify_utils.notify(
			NotificationEvent.backup_start,
			operator=self.operator,
			source=self.source,
			extra={
				'comment': self.comment,
				'tags': self.backup_tags.to_dict() if self.backup_tags is not None else {},
			},
		)

		backup: Optional[BackupInfo] = None
		bls = None
		cost_total: Optional[float] = None
		error: Optional[Exception] = None
		failure_message: Optional[str] = None
		succeeded = False

		try:
			with contextlib.ExitStack() as exit_stack:
				exit_stack.enter_context(self._CreateBackupTask__autosave_disabler())

				timer = Timer()
				if self.server.is_server_running():
					if len(cmd_save_all_worlds := self.config.server.commands.save_all_worlds) > 0:
						self.server.execute(cmd_save_all_worlds)
					if len(self.config.server.saved_world_regex) > 0:
						self._CreateBackupTask__waiting_world_save = True
						wait_world_saved_done_ok = self.world_saved_done.wait(timeout=self.config.server.save_world_max_wait.value)
						self._CreateBackupTask__waiting_world_save = False
						if self.aborted_event.is_set():
							self.broadcast(self.get_aborted_text())
							failure_message = 'aborted'
							return None
						if not wait_world_saved_done_ok:
							self.broadcast(self.tr('abort.save_wait_time_out').set_color(RColor.red))
							failure_message = 'save_wait_time_out'
							return None
				cost_save_wait = timer.get_and_restart()
				if self.plugin_unloaded_event.is_set():
					self.broadcast(self.tr('abort.unloaded').set_color(RColor.red))
					failure_message = 'plugin_unloaded'
					return None

				action = CreateBackupAction(self.operator, self.comment, tags=self.backup_tags)
				backup = action.run()
				bls = action.get_new_blobs_summary()
				cost_create = timer.get_elapsed()
				cost_total = cost_save_wait + cost_create

				self.logger.info('Time costs: save wait {}s, create backup {}s'.format(round(cost_save_wait, 2), round(cost_create, 2)))
				self.broadcast(self.tr(
					'completed',
					TextComponents.backup_id(backup.id),
					TextComponents.number(f'{round(cost_total, 2)}s').h(self.tr(
						'cost.hover',
						TextComponents.number(f'{round(cost_save_wait, 2)}s'),
						TextComponents.number(f'{round(cost_create, 2)}s'),
					)),
					TextComponents.backup_size(backup),
					TextComponents.blob_list_summary_store_size(bls),
				))
				succeeded = True
				return backup.id
		except Exception as e:
			error = e
			raise
		finally:
			if succeeded and backup is not None:
				notify_utils.notify(
					NotificationEvent.backup_success,
					backup=backup,
					operator=self.operator,
					source=self.source,
					cost_s=cost_total,
					extra={
						'new_blobs': {
							'count': getattr(bls, 'count', None),
							'raw_size': getattr(bls, 'raw_size', None),
							'stored_size': getattr(bls, 'stored_size', None),
						} if bls is not None else {},
					},
				)
			else:
				notify_utils.notify(
					NotificationEvent.backup_failure,
					operator=self.operator,
					source=self.source,
					message=failure_message,
					error=error,
				)

	# Mark patched and keep original in case we need to restore
	run.__dict__[_PATCHED_FLAG] = True
	run.__dict__['_prime_backup_notify_patch_original'] = orig_run
	CreateBackupTask.run = run


def _patch_restore_backup_task():
	from prime_backup.mcdr.task.backup.restore_backup_task import RestoreBackupTask

	if getattr(RestoreBackupTask.run, _PATCHED_FLAG, False):
		return

	orig_run = RestoreBackupTask.run

	def run(self):
		restore_backup: Optional[BackupInfo] = None
		restore_cost: Optional[float] = None
		error: Optional[Exception] = None
		failure_message: Optional[str] = None
		succeeded = False
		try:
			if self.backup_id is None:
				backup_filter = BackupFilter()
				backup_filter.requires_non_temporary_backup()
				candidates = ListBackupAction(backup_filter=backup_filter, limit=1).run()
				if len(candidates) == 0:
					self.reply_tr('no_backup')
					failure_message = 'no_backup'
					return
				backup = candidates[0]
			else:
				backup = GetBackupAction(self.backup_id).run()
			restore_backup = backup

			self._RestoreBackupTask__can_abort = True
			self.broadcast(self.tr('show_backup', TextComponents.backup_brief(backup)))
			if self.needs_confirm:
				if not self.wait_confirm(self.tr('confirm_target')):
					failure_message = 'aborted'
					return

			server_was_running = self.server.is_server_running()
			if server_was_running:
				if not self._RestoreBackupTask__countdown_and_stop_server(backup):
					failure_message = 'aborted'
					return
			else:
				self.logger.info('Found an already-stopped server')
			self._RestoreBackupTask__can_abort = False

			notify_utils.notify(
				NotificationEvent.restore_start,
				backup=backup,
				operator=Operator.of(self.source),
				source=self.source,
			)

			timer = Timer()
			if self.config.command.backup_on_restore:
				self.logger.info('Creating backup of existing files to avoid idiot')
				pre_restore_backup = CreateBackupAction(
					Operator.pb(PrimeBackupOperatorNames.pre_restore),
					backup_utils.create_translated_backup_comment('pre_restore', backup.id),
					tags=BackupTags().set(BackupTagName.temporary, True),
				).run()
				pre_restore_backup_id = f'#{pre_restore_backup.id}'
			else:
				pre_restore_backup_id = 'N/A'
			cost_backup = timer.get_and_restart()

			self.logger.info('Restoring to backup #{} (fail_soft={}, verify_blob={})'.format(backup.id, self.fail_soft, self.verify_blob))
			failures = ExportBackupToDirectoryAction(
				backup.id, self.config.source_path,
				restore_mode=True,
				fail_soft=self.fail_soft,
				verify_blob=self.verify_blob,
				retain_patterns=self.config.backup.retain_patterns,
			).run()
			cost_restore = timer.get_and_restart()
			restore_cost = cost_backup + cost_restore

			if len(failures) > 0:
				self.logger.error('Found {} failures during backup export'.format(len(failures)))
				for line in failures.to_lines():
					self.logger.error(line.to_colored_text())
				failure_message = 'export_failures: {}'.format(len(failures))

			self.logger.info('Restore to backup #{} done, cost {}s (backup {}s, restore {}s){}'.format(
				backup.id, round(cost_backup + cost_restore, 2), round(cost_backup, 2), round(cost_restore, 2),
				', starting the server' if server_was_running else ''
			))

			if len(failures) == 0:
				succeeded = True

			if server_was_running:
				self.server.start()

			with log_utils.open_file_logger('restore') as file_logger:
				file_logger.info('{} restored world to backup #{} (date={}, comment={!r}), pre-restore temp backup: {}'.format(
					self.source, backup.id, backup.date_str, backup.comment, pre_restore_backup_id,
				))
		except Exception as e:
			error = e
			raise
		finally:
			if succeeded:
				notify_utils.notify(
					NotificationEvent.restore_success,
					backup=restore_backup,
					operator=Operator.of(self.source),
					source=self.source,
					cost_s=restore_cost,
				)
			else:
				notify_utils.notify(
					NotificationEvent.restore_failure,
					backup=restore_backup,
					operator=Operator.of(self.source),
					source=self.source,
					message=failure_message,
					error=error,
				)

	run.__dict__[_PATCHED_FLAG] = True
	run.__dict__['_prime_backup_notify_patch_original'] = orig_run
	RestoreBackupTask.run = run


def _install_test_notify_command(server: PluginServerInterface):
	from prime_backup.mcdr import mcdr_entrypoint as pb
	cm = getattr(pb, 'command_manager', None)
	if cm is None:
		return
	if getattr(cm, '_prime_backup_notify_patch_test_cmd', False):
		return

	root = getattr(cm, '_CommandManager__root_node', None)
	if root is None:
		return

	# Ensure permission field exists and matches notify-dev default
	try:
		perm = cm.config.command.permission
		if not hasattr(perm, 'test'):
			setattr(perm, 'test', 4)
	except Exception:
		pass

	def denied_text():
		from prime_backup.utils.mcdr_utils import tr
		return tr('error.permission_denied').set_color(RColor.red)

	def has_perm(source: CommandSource) -> bool:
		level = getattr(getattr(cm.config.command, 'permission', None), 'get', lambda _: 1)('test')
		return source.has_permission(level)

	def cmd_test_notify(source: CommandSource, context: CommandContext):
		config = getattr(notify_utils, '_notification_config', None)
		if config is None or not config.enabled or len(config.endpoints) == 0:
			reply_message(source, RText(server.tr('prime_backup.command.test_notify.disabled'), RColor.yellow))
			return

		event = context.get('event', NotificationEvent.backup_success)
		reply_message(source, RText(server.tr('prime_backup.command.test_notify.sending', event.value), RColor.gray))

		start_ts = time.time()
		results = notify_utils.notify_with_results(
			event,
			operator=Operator.of(source),
			source=source,
			message='manual_test',
		)
		elapsed = time.time() - start_ts

		for endpoint_name, success, error_msg, duration in results:
			if success:
				msg = server.tr('prime_backup.command.test_notify.endpoint_success', endpoint_name, f'{duration:.2f}s')
				reply_message(source, RText(msg, RColor.green))
			else:
				msg = server.tr('prime_backup.command.test_notify.endpoint_failed', endpoint_name, error_msg)
				reply_message(source, RText(msg, RColor.red))

		ok_count = len([r for r in results if r[1]])
		summary = server.tr('prime_backup.command.test_notify.summary', ok_count, len(results), f'{elapsed:.2f}s')
		reply_message(source, RText(summary, RColor.gray))

	# Build nodes under existing root tree
	node_test = Literal('test').requires(has_perm, denied_text)
	node_notify = Literal('notify')
	node_event = Enumeration('event', NotificationEvent)

	node_test.then(node_notify)
	node_notify.then(node_event)
	node_notify.runs(cmd_test_notify)
	node_event.runs(cmd_test_notify)

	root.then(node_test)
	setattr(cm, '_prime_backup_notify_patch_test_cmd', True)


def apply_all(server: PluginServerInterface, *, patch_tasks: bool, patch_commands: bool):
	if patch_tasks:
		_patch_create_backup_task()
		_patch_restore_backup_task()
	if patch_commands:
		_install_test_notify_command(server)
