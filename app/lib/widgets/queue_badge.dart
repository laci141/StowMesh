import 'dart:async';

import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../session.dart';
import '../step_queue.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';
import '../ui_log.dart';
import 'scan_bar.dart';
import 'work_steps.dart' show parseQty, qtyText;

/// Design 20, chapter 7: the network and the queue of the device in the header of the home page and of every work
/// screen — a green dot with network and nothing waiting, grey "no network · 12" offline, orange from 80 % of the
/// limit of the warehouse, red with steps the server refused. A tap opens the list ("Not through"). A server without
/// the queue (limit 0) shows nothing. [compact] (the header of a work screen, narrow on the Zebra): the colour, the
/// icon and the number only.
class QueueBadge extends StatelessWidget {
  const QueueBadge({super.key, this.compact = false});

  final bool compact;

  @override
  Widget build(BuildContext context) {
    final app = App.of(context);
    final queue = app.session.queue;
    return ListenableBuilder(
      listenable: queue,
      builder: (context, _) {
        if (!queue.isOpen || (queue.maxSteps <= 0 && queue.length == 0)) return const SizedBox.shrink();
        final c = context.stowColors;
        final refused = queue.refused.length, waiting = queue.waiting;
        final small = isCompact(context);
        final (String state, Color color, IconData icon, String text) = switch (()) {
          _ when refused > 0 => ('refused', c.error, Icons.error,
              compact ? '$refused' : app.t('offline.badge_refused', {'n': refused})),
          _ when queue.nearLimit => ('near', c.warn, Icons.cloud_off,
              compact ? '$waiting' : app.t('offline.badge_waiting', {'n': waiting})),
          _ when !queue.online => ('offline', c.disabled, Icons.cloud_off,
              compact ? '$waiting' : app.t('offline.badge_offline', {'n': waiting})),
          _ when waiting > 0 => ('waiting', c.done, Icons.cloud_upload, '$waiting'),
          _ => ('online', c.done, Icons.circle, ''),
        };
        return Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4),
          child: InkWell(
            key: const Key('queue.badge'),
            borderRadius: BorderRadius.circular(16),
            onTap: queue.length == 0 ? null : () => showQueue(context),
            child: Container(
              key: Key('queue.state.$state'),
              padding: EdgeInsets.symmetric(horizontal: text.isEmpty ? 4 : (compact ? 6 : 8), vertical: 4),
              decoration: text.isEmpty
                  ? null
                  : BoxDecoration(color: color, borderRadius: BorderRadius.circular(16)),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                Icon(icon, size: text.isEmpty ? 12 : (small ? 16 : 20), color: text.isEmpty ? color : Colors.white),
                if (text.isNotEmpty) ...[
                  const SizedBox(width: 4),
                  Flexible(
                    child: Text(text,
                        key: const Key('queue.badge.text'),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                            color: Colors.white, fontSize: small ? 13 : 15, fontWeight: FontWeight.w800)),
                  ),
                ],
              ]),
            ),
          ),
        );
      },
    );
  }
}

/// What the person does with the goods of a refused step (design 20, table 4.1).
String physicalAction(T t, String command) => t(switch (command) {
      'count_scan' || 'finish_location' => 'offline.act_count',
      'pick' || 'pick_later' || 'collect_stop' || 'sort_item' || 'merge_order' || 'pick_short' || 'issue_stock' || 'lend' => 'offline.act_pick',
      'putaway' || 'tag_move' => 'offline.act_move',
      _ => 'offline.act_receive',
    });

/// What the person does with the goods of [q] in "Not through". The office booked the goods of a step it settled where
/// they lie: put back, they would be where the system does not have them (review v23 A1). [drop] = asked before dropping.
String goodsAction(T t, StepQueue queue, QueuedStep q, {bool drop = false}) {
  final dropped = q.step.command == StepQueue.dropCommand;
  return switch ((dropped ? q.shown : q.refused)?['code']) {
    'step_settled' => t('offline.act_settled'),
    'step_conflict' => t('offline.act_conflict'),
    _ when !dropped && queue.isRepeated(q) => t('offline.act_repeated'),
    _ when q.isLocal && !dropped && !drop => t('offline.act_again'),
    _ => physicalAction(t, dropped ? '${q.step.args['dropped_command']}' : q.step.command),
  };
}

/// The list of the queue: the steps the server refused ("Not through") with the reason and what to do with the goods,
/// each to drop (after a question; the record of the app keeps it) or to send again with a corrected quantity (the
/// same step id), and how many steps still wait.
Future<void> showQueue(BuildContext context) {
  final app = App.of(context);
  final queue = app.session.queue;
  final t = app.t;
  final asked = ValueNotifier(false); // until then the goods may be settled by the office already
  unawaited(app.session.askSettled().whenComplete(() => asked.value = true));
  return showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    builder: (ctx) => ListenableBuilder(
      listenable: Listenable.merge([queue, asked]),
      builder: (ctx, _) {
        final refused = queue.refused, stuck = queue.stuck;
        final unanswered = [for (final q in refused) if (q.isLocal && !queue.isRepeated(q)) q]; // each repeated one after a look
        final cs = Theme.of(ctx).colorScheme;
        final c = ctx.stowColors;
        return SafeArea(
          top: false,
          child: ConstrainedBox(
            constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(ctx).height * 0.85),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
                child: Text(t('offline.title'), style: Theme.of(ctx).textTheme.titleLarge),
              ),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 16),
                child: Text(
                    key: const Key('queue.summary'),
                    [
                      queue.online ? t('offline.online') : t('offline.no_network'),
                      t('offline.waiting', {'n': queue.waiting}),
                      if (queue.waitsForLogin) t('offline.waits_login'),
                      if (queue.full) t('offline.full') else if (queue.nearLimit) t('offline.near_limit'),
                    ].join(' · '),
                    style: TextStyle(fontSize: 16, color: cs.onSurfaceVariant)),
              ),
              if (refused.isNotEmpty)
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
                  child: Text(t('offline.not_through', {'n': refused.length}),
                      style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800, color: c.error)),
                ),
              Flexible(
                child: ListView(shrinkWrap: true, padding: const EdgeInsets.all(12), children: [
                  if (stuck != null) _Stuck(stuck),
                  if (unanswered.length > 1)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 8),
                      child: FilledButton(
                          key: const Key('queue.again_all'),
                          onPressed: () => _again(app.session, unanswered),
                          child: Text(t('offline.again_all', {'n': unanswered.length}))),
                    ),
                  for (final q in refused) _Refused(q, asked: asked.value, key: ValueKey('queue.refused.${q.step.id}')),
                ]),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
                child: Row(children: [
                  Expanded(
                      child: OutlinedButton(
                          onPressed: () => Navigator.pop(ctx), child: Text(t('common.ok')))),
                  if (queue.waiting > 0) ...[
                    const SizedBox(width: StowSizes.gapSecondary),
                    Expanded(
                      child: FilledButton(
                          key: const Key('queue.send_now'),
                          onPressed: app.session.flushQueue,
                          child: Text(t('offline.send_now'))),
                    ),
                  ],
                ]),
              ),
            ]),
          ),
        );
      },
    ),
  );
}

Future<void> _again(Session session, List<QueuedStep> steps) async {
  for (final q in steps) {
    if (!await session.laterAside(q)) return;
    uiLog.add('msg', {'level': 'queue_again', 'step_id': q.step.id, 'command': q.step.command, 'code': q.refused?['code']});
  }
  await session.queue.again(steps);
  await session.flushQueue();
}

/// Review v21 A7: the step at the head of the queue the server does not answer, though it answers otherwise.
class _Stuck extends StatelessWidget {
  const _Stuck(this.q);

  final QueuedStep q;

  @override
  Widget build(BuildContext context) {
    final session = App.of(context).session, t = App.of(context).t, c = context.stowColors;
    return Card(
      key: const Key('queue.stuck'),
      color: c.warnContainer,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(q.label ?? q.step.command,
              style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800, color: c.onWarnContainer)),
          const SizedBox(height: 4),
          Text(t('offline.no_answer'), style: TextStyle(fontSize: 16, color: c.onWarnContainer)),
          const SizedBox(height: 8),
          OutlinedButton(
            key: const Key('queue.set_aside'),
            onPressed: () async {
              uiLog.add('msg', {'level': 'queue_set_aside', 'step_id': q.step.id, 'command': q.step.command});
              await session.queue.setAside(q);
              await session.flushQueue(); // the others go now
            },
            child: Text(t('offline.set_aside')),
          ),
        ]),
      ),
    );
  }
}

class _Refused extends StatefulWidget {
  const _Refused(this.q, {required this.asked, super.key});

  final QueuedStep q;

  /// The server said whether the office settled the step, or gave no answer.
  final bool asked;

  @override
  State<_Refused> createState() => _RefusedState();
}

class _RefusedState extends State<_Refused> {
  bool _asking = false;

  @override
  Widget build(BuildContext context) {
    final q = widget.q;
    final app = App.of(context);
    final t = app.t;
    final c = context.stowColors;
    final queue = app.session.queue;
    // dropped already, only the server failed to take that (review run 333): it can but go again
    final dropped = q.step.command == StepQueue.dropCommand;
    if (widget.asked) unawaited(queue.tell(q)); // the card below says it
    // a colleague counted the place meanwhile (count_conflict): another quantity would be refused the same way, the
    // place is counted again (review v20 A21)
    // no answer came: the server may have the step with its first quantity, another one would be refused as a conflict
    // (review v22 A4); after such a refusal the server has the step, the goods are not taken back
    final hasQty = q.step.args['qty'] != null &&
        !q.isLocal &&
        q.step.args['mode'] != 'not_found' &&
        !const {'step_conflict', 'step_settled', 'count_conflict'}.contains(q.refused?['code']);
    return Card(
      color: c.errorContainer,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(q.label ?? q.step.command,
              style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800, color: c.onErrorContainer)),
          const SizedBox(height: 4),
          Text(
              switch (q.refused?['code']) {
                _ when dropped => t('offline.drop_untold'),
                'set_aside' => t('offline.aside'),
                _ when q.isLocal => t('offline.no_answer'),
                _ => '${q.refused?['message'] ?? ''}',
              },
              style: TextStyle(fontSize: 16, color: c.onErrorContainer)),
          const SizedBox(height: 4),
          Text(widget.asked ? goodsAction(t, queue, q) : '…',
              key: const Key('queue.refused.action'),
              style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: c.onErrorContainer)),
          const SizedBox(height: 8),
          Row(children: [
            if (!dropped) ...[
              Expanded(
                child: OutlinedButton(
                  key: const Key('queue.discard'),
                  onPressed: _asking ? null : () async {
                    setState(() => _asking = true);
                    await app.session.askSettled(); // the list may be open for long
                    if (!context.mounted) return;
                    setState(() => _asking = false);
                    if (!queue.steps.contains(q)) return;
                    unawaited(queue.tell(q));
                    final yes = await _ask(context, t('offline.discard_q'), goodsAction(t, queue, q, drop: true));
                    if (yes != true) return;
                    uiLog.add('msg', {
                      'level': 'queue_discard',
                      'step_id': q.step.id,
                      'command': q.step.command,
                      'doc': q.doc,
                      'code': q.refused?['code'],
                    });
                    await queue.discard(q);
                    await app.session.flushQueue(); // the later steps of its document it held back go now
                  },
                  child: Text(t('offline.discard')),
                ),
              ),
              const SizedBox(width: StowSizes.gapSecondary),
            ],
            Expanded(
              child: FilledButton(
                key: const Key('queue.again'),
                onPressed: () => _again(app.session, [q]),
                child: Text(t('offline.again'), textAlign: TextAlign.center),
              ),
            ),
          ]),
          if (StepQueue.canHandOver(q)) ...[
            const SizedBox(height: 8),
            OutlinedButton(
              key: const Key('queue.hand_over'),
              onPressed: () async {
                if (await _ask(context, t('offline.hand_over'), t('offline.hand_over_q'), yes: t('offline.hand_over')) != true) return;
                uiLog.add('msg', {'level': 'queue_hand_over', 'step_id': q.step.args['dropped_step'], 'command': q.step.args['dropped_command'], 'code': q.refused?['code']});
                await queue.handOver(q);
              },
              child: Text(t('offline.hand_over'), textAlign: TextAlign.center),
            ),
          ],
          if (hasQty) ...[
            const SizedBox(height: 8),
            OutlinedButton(
              key: const Key('queue.resend'),
              onPressed: () async {
                final v = await askCode(context, t('offline.resend_qty'),
                    const TextInputType.numberWithOptions(decimal: true));
                final qty = v == null ? null : parseQty(v);
                if (qty == null || !await app.session.laterAside(q)) return;
                await queue.resend(q, {...q.step.args, 'qty': qtyText(qty)});
                await app.session.flushQueue();
              },
              child: Text(t('offline.resend')),
            ),
          ],
        ]),
      ),
    );
  }
}

Future<bool?> _ask(BuildContext context, String text, String detail, {String? yes}) {
  final t = App.of(context).t;
  return showDialog<bool>(
    context: context,
    builder: (ctx) => AlertDialog(
      content: Column(mainAxisSize: MainAxisSize.min, children: [
        Text(text, style: Theme.of(ctx).textTheme.titleLarge),
        const SizedBox(height: 8),
        Text(detail),
      ]),
      actions: [
        TextButton(onPressed: () => Navigator.pop(ctx, false), child: Text(t('common.cancel'))),
        FilledButton(
            key: const Key('queue.discard.yes'),
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(yes ?? t('offline.discard'))),
      ],
    ),
  );
}
