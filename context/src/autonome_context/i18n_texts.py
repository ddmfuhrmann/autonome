"""Catalog texts of the settings help, status and action labels, MCP texts, in en and pt-BR.

Written per language in the shape of what they replace (path -> (label, help), role -> gloss) and flattened
into `i18n.CATALOG` keys: `field.<path>.label|help`, `role.<name>`; the other keys are written flat."""

# Label and one line for each config field that has no `description` in the schema, by config path
# (list and dict levels leave no segment: `gates.name`, `models.effort`). The settings page shows them.
_FIELD_EN: dict[str, tuple[str, str]] = {
    "gates": ("Gates", "Run from cheapest to most expensive; the first one that blocks and fails stops the rest."),
    "gates.name": ("Name", "Identifies the gate in results and failure messages."),
    "gates.mode": ("Mode", "fix runs and moves on; block must pass for the task to continue."),
    "gates.timeout_s": ("Timeout (s)", "Seconds until the gate is interrupted and counted as a failure."),
    "retries": ("Retries", "How many times the implementer goes back to a task whose gates failed."),
    "retries.max": ("Max retries", "Attempts after the first failure; beyond that the task is blocked."),
    "retries.stop_on_repeat": ("Stop on repeat", "Blocks the task when the same failure shows up twice in a row."),
    "budget": ("Budget", "Token and time limits per task and per plan."),
    "budget.task_tokens": ("Task tokens", "Token ceiling for one task. Accepts 400k or 3M."),
    "budget.task_minutes": ("Task minutes", "Minutes ceiling for one task."),
    "budget.plan_tokens": ("Plan tokens", "Token ceiling for all the tasks of a plan. Accepts 400k or 3M."),
    "hold_before_merge": ("Hold before merge", "Stops before merge until you approve. Blocks the queue."),
    "hold_before_merge.features": ("Hold before merge", "Stops before merge until you approve. Blocks the queue."),
    "review_after_merge": ("Review after merge", "Merges, then you review later. Never blocks."),
    "review_after_merge.features": ("Review after merge", "Merges, then you review later. Never blocks."),
    "schedules": ("Schedules", "Scheduled checks that only queue tasks into a maintenance plan."),
    "schedules.name": ("Name", "Identifies the scheduled check."),
    "schedules.kind": ("Kind", "command runs a command; doc-drift compares docs and code; main-red watches main; "
                               "simplify reads recently changed code and proposes simplifications."),
    "schedules.every_hours": ("Every (hours)", "Interval between two runs."),
    "schedules.max_tasks": ("Max tasks", "Kind simplify only: most tasks one run queues, from 1 to 10. Empty: 3."),
    "task_size": ("Task size", "How big one task may be; plans split bigger tasks and the runner records the ones that go over."),
    "task_size.max_lines": ("Max lines", "Changed lines of code per task, tests and docs not counted. "
                                         "Plans split bigger tasks; the runner records the ones that go over."),
    "merge": ("Merge", "How a finished task reaches main."),
    "merge.mode": ("Mode", "ff: the runner fast-forwards main. pr: it pushes the task's branch and opens a pull request."),
    "merge.pr": ("Pull request", "manual: you merge it on GitHub. auto: GitHub merges it when the checks pass."),
    "review": ("Review", "A reviewer reads each task's diff before merge."),
    "review.enabled": ("Review diffs", "When off, tasks go to merge without the reviewer."),
    "smoke_test": ("Smoke test", "Tries the finished feature in a running environment, with fakes and never real services."),
    "smoke_test.checks": ("Checks", "Scripts that run against the live environment before the tester."),
    "smoke_test.checks.name": ("Name", "Identifies the check in results."),
    "smoke_test.checks.timeout_s": ("Timeout (s)", "Seconds until the check is interrupted and counted as a failure."),
    "triage": ("Triage", "A classifier judges deviations in place of the human; the Jev key stays in the runner's environment."),
    "triage.model": ("Model", "jev-latest, haiku or off; off does not write the block."),
    "triage.fallback": ("Fallback", "Model used when the main one fails: haiku or off."),
    "permissions": ("Permissions", "auto uses the Agent SDK classifier; the hard limits stay."),
    "models": ("Models", "Model and effort of each role; roles you do not change keep the default."),
    "models.model": ("Model", "The role's model name, for example sonnet or haiku."),
    "models.effort": ("Effort", "How much the model thinks: low, medium, high, xhigh or max."),
}

_FIELD_PT: dict[str, tuple[str, str]] = {
    "gates": ("Gates", "Rodam do mais barato ao mais caro; o primeiro que bloqueia e falha impede os outros."),
    "gates.name": ("Nome", "Identifica o gate nos resultados e nas mensagens de falha."),
    "gates.mode": ("Modo", "fix roda e segue em frente; block precisa passar para a task continuar."),
    "gates.timeout_s": ("Timeout (s)", "Segundos até o gate ser interrompido e contado como falha."),
    "retries": ("Tentativas", "Quantas vezes o implementer volta a uma task cujos gates falharam."),
    "retries.max": ("Máximo de tentativas", "Tentativas depois da primeira falha; passando disso a task é bloqueada."),
    "retries.stop_on_repeat": ("Parar se repetir", "Bloqueia a task quando a mesma falha aparece duas vezes seguidas."),
    "budget": ("Orçamento", "Limites de tokens e de tempo por task e por plano."),
    "budget.task_tokens": ("Tokens da task", "Teto de tokens de uma task. Aceita 400k ou 3M."),
    "budget.task_minutes": ("Minutos da task", "Teto de minutos de uma task."),
    "budget.plan_tokens": ("Tokens do plano", "Teto de tokens de todas as tasks de um plano. Aceita 400k ou 3M."),
    "hold_before_merge": ("Espera antes do merge", "Para antes do merge até você aprovar. Bloqueia a fila."),
    "hold_before_merge.features": ("Espera antes do merge", "Para antes do merge até você aprovar. Bloqueia a fila."),
    "review_after_merge": ("Revisão depois do merge", "Faz o merge e você revisa depois. Nunca bloqueia."),
    "review_after_merge.features": ("Revisão depois do merge", "Faz o merge e você revisa depois. Nunca bloqueia."),
    "schedules": ("Agendas", "Verificações agendadas que só enfileiram tasks num plano de manutenção."),
    "schedules.name": ("Nome", "Identifica a verificação agendada."),
    "schedules.kind": ("Tipo", "command roda um comando; doc-drift compara docs e código; main-red vigia a main; "
                               "simplify lê o código alterado há pouco e propõe simplificações."),
    "schedules.every_hours": ("A cada (horas)", "Intervalo entre duas execuções."),
    "schedules.max_tasks": ("Máximo de tasks", "Só no tipo simplify: mais tasks que uma execução enfileira, de 1 a 10. Vazio: 3."),
    "task_size": ("Tamanho da task", "Quão grande uma task pode ser; os planos dividem tasks maiores e o runner registra as que passam."),
    "task_size.max_lines": ("Máximo de linhas", "Linhas de código alteradas por task, sem contar testes e docs. "
                                                "Os planos dividem tasks maiores; o runner registra as que passam."),
    "merge": ("Merge", "Como uma task pronta chega à main."),
    "merge.mode": ("Modo", "ff: o runner avança a main. pr: ele envia a branch da task e abre um pull request."),
    "merge.pr": ("Pull request", "manual: você faz o merge no GitHub. auto: o GitHub faz o merge quando os checks passam."),
    "review": ("Revisão", "Um revisor lê o diff de cada task antes do merge."),
    "review.enabled": ("Revisar diffs", "Desligado, as tasks vão ao merge sem o revisor."),
    "smoke_test": ("Smoke test", "Testa a feature pronta num ambiente rodando, com fakes e nunca serviços reais."),
    "smoke_test.checks": ("Checks", "Scripts que rodam contra o ambiente de pé antes do tester."),
    "smoke_test.checks.name": ("Nome", "Identifica o check nos resultados."),
    "smoke_test.checks.timeout_s": ("Timeout (s)", "Segundos até o check ser interrompido e contado como falha."),
    "triage": ("Triage", "Um classificador julga as deviations no lugar do humano; a chave do Jev fica no ambiente do runner."),
    "triage.model": ("Modelo", "jev-latest, haiku ou off; off não escreve o bloco."),
    "triage.fallback": ("Reserva", "Modelo usado quando o principal falha: haiku ou off."),
    "permissions": ("Permissões", "auto usa o classificador do Agent SDK; os limites rígidos continuam."),
    "models": ("Modelos", "Modelo e esforço de cada papel; os papéis que você não muda ficam no padrão."),
    "models.model": ("Modelo", "O nome do modelo do papel, por exemplo sonnet ou haiku."),
    "models.effort": ("Esforço", "Quanto o modelo pensa: low, medium, high, xhigh ou max."),
}

# One line per agent role, for the models section.
_ROLE_EN = {
    "implementer": "Writes the code of each task.",
    "reviewer": "Reads the task's diff before merge and sends back what blocks.",
    "preflight": "Checks the plan against main before the first task.",
    "tester": "Exercises the plan's criteria in the running app, in the smoke test.",
    "retro": "Reads a wave's evidence and proposes conventions.",
    "handoff": "Writes a session's handoff from the facts.",
    "docs": "Rewrites the features' living docs.",
    "simplifier": "Reads recently changed code and proposes simplification tasks.",
    "staff": "Senior agent that takes over a task about to block: fixes it or the rule behind a gate, "
             "closes it as already satisfied, or revises its spec.",
}
_ROLE_PT = {
    "implementer": "Escreve o código de cada task.",
    "reviewer": "Lê o diff da task antes do merge e devolve o que bloqueia.",
    "preflight": "Confere o plano com a main antes da primeira task.",
    "tester": "Exercita os critérios do plano no app rodando, no smoke test.",
    "retro": "Lê as evidências de uma onda e propõe convenções.",
    "handoff": "Escreve o handoff de uma sessão a partir dos fatos.",
    "docs": "Reescreve os docs vivos das features.",
    "simplifier": "Lê o código alterado há pouco e propõe tasks de simplificação.",
    "staff": "Agente sênior que assume uma task prestes a bloquear: corrige ela ou a regra por trás de um gate, "
             "fecha como já satisfeita ou revisa a spec.",
}


def _flat(fields: dict[str, tuple[str, str]], roles: dict[str, str]) -> dict[str, str]:
    out = {}
    for path, (label, help_text) in fields.items():
        out[f"field.{path}.label"], out[f"field.{path}.help"] = label, help_text
    return out | {f"role.{role}": gloss for role, gloss in roles.items()}


# Labels of statuses, document types and search modes (`|label` in templates, `label()` in code).
_STATUS_EN = {
    "on_hold": "On hold", "in_pr": "In PR", "merge-failed": "Merge failed", "fts": "Full-text",
    "draft": "Draft", "approved": "Approved", "abandoned": "Abandoned", "done": "Done", "held": "Held",
    "blocked": "Blocked", "running": "Running", "pending": "Pending", "paused": "Paused", "released": "Released",
    "proposed": "Proposed", "active": "Active", "rejected": "Rejected", "accepted": "Accepted",
    "superseded": "Superseded", "revised": "Revised", "archived": "Archived",
    "handoff": "Handoff", "plan": "Plan", "task": "Task", "decision": "Decision", "convention": "Convention",
    "gate_config": "Gate config", "design": "Design", "feature_doc": "Feature doc", "wave": "Wave",
    "backlog": "Backlog", "vector": "Vector", "hybrid": "Hybrid",
}
_STATUS_PT = {
    "on_hold": "Em espera", "in_pr": "Em PR", "merge-failed": "Merge falhou", "fts": "Texto completo",
    "draft": "Rascunho", "approved": "Aprovado", "abandoned": "Abandonado", "done": "Concluído", "held": "Retido",
    "blocked": "Bloqueado", "running": "Rodando", "pending": "Pendente", "paused": "Pausado", "released": "Liberado",
    "proposed": "Proposto", "active": "Ativo", "rejected": "Recusado", "accepted": "Aceito",
    "superseded": "Substituído", "revised": "Revisado", "archived": "Arquivado",
    "handoff": "Handoff", "plan": "Plano", "task": "Task", "decision": "Decisão", "convention": "Convenção",
    "gate_config": "Config de gates", "design": "Design", "feature_doc": "Doc da feature", "wave": "Onda",
    "backlog": "Backlog", "vector": "Vetorial", "hybrid": "Híbrida",
}

# What each button of a decision says and does; keyed by (type, from, to) as `action.<type>.<from>.<to>`.
_ACTION_EN = {
    "plan.held.revised": "Accept revision", "plan.held.approved": "Keep original",
    "plan.blocked.approved": "Try again", "plan.blocked.done": "Accept as is",
    "task.on_hold.released": "Release to merge", "task.on_hold.pending": "Play again",
    "task.blocked.pending": "Try again", "convention.proposed.active": "Adopt",
}
_ACTION_PT = {
    "plan.held.revised": "Aceitar revisão", "plan.held.approved": "Manter o original",
    "plan.blocked.approved": "Tentar de novo", "plan.blocked.done": "Aceitar como está",
    "task.on_hold.released": "Liberar para o merge", "task.on_hold.pending": "Rodar de novo",
    "task.blocked.pending": "Tentar de novo", "convention.proposed.active": "Adotar",
}
_VERB_EN = {"approved": "Approve", "accepted": "Accept", "rejected": "Reject", "abandoned": "Abandon",
            "released": "Release", "active": "Adopt", "superseded": "Supersede", "pending": "Play again", "done": "Done"}
_VERB_PT = {"approved": "Aprovar", "accepted": "Aceitar", "rejected": "Recusar", "abandoned": "Abandonar",
            "released": "Liberar", "active": "Adotar", "superseded": "Substituir", "pending": "Rodar de novo",
            "done": "Concluir"}
_QUESTION_EN = {
    "wave.draft": "Approve the whole wave?", "plan.draft": "Approve this plan?",
    "plan.held": "Accept the revised plan?", "plan.blocked": "The smoke_test kept failing. What now?",
    "task.on_hold": "Release this task to merge?", "task.blocked": "Play it again?",
    "decision.proposed": "Accept this decision?", "convention.proposed": "Adopt this convention?",
}
_QUESTION_PT = {
    "wave.draft": "Aprovar a onda inteira?", "plan.draft": "Aprovar este plano?",
    "plan.held": "Aceitar o plano revisado?", "plan.blocked": "O smoke_test continuou falhando. E agora?",
    "task.on_hold": "Liberar esta task para o merge?", "task.blocked": "Rodar de novo?",
    "decision.proposed": "Aceitar esta decisão?", "convention.proposed": "Adotar esta convenção?",
}
_EFFECT_EN = {
    "wave.draft.approved": "Every plan in the wave is approved; their tasks enter the queue and play "
                           "in the order shown, each plan after the ones it depends on.",
    "wave.draft.abandoned": "The wave is dropped. Its plans stay drafts and can be approved on their own.",
    "wave.approved.abandoned": "The wave is dropped. Its plans keep their own status; merged work stays on main.",
    "plan.draft.approved": "Its tasks enter the queue and the runner plays them in order.",
    "plan.draft.abandoned": "The plan is dropped; nothing is queued.",
    "plan.approved.abandoned": "No task of the plan is played any more. Merged work stays on main.",
    "plan.held.revised": "The unplayed tasks are replaced by the revised ones and the plan starts.",
    "plan.held.approved": "The plan starts as written; the preflight notes stay attached to it.",
    "plan.held.abandoned": "The plan is dropped; plans that wait for it never start.",
    "plan.blocked.approved": "One more smoke_test, with fresh fix rounds.",
    "plan.blocked.done": "The feature is done as it is; the plans after it may play.",
    "plan.blocked.abandoned": "The plan is dropped; plans that wait for it never start.",
    "task.on_hold.released": "The runner merges the branch into main next.",
    "task.on_hold.pending": "Back to pending: a new session plays it again.",
    "task.blocked.pending": "Back to pending: a new session plays it again.",
    "task.in_pr.pending": "Back to pending: a new session plays it again; the pull request stays on GitHub.",
    "task.blocked.abandoned": "The task is dropped; tasks that depend on it never start.",
    "task.paused.abandoned": "The task is dropped and its kept session and worktree are not used again; "
                             "tasks that depend on it never start.",
    "task.pending.abandoned": "The task is dropped; tasks that depend on it never start.",
    "convention.proposed.active": "Injected into every agent session that touches its layers.",
    "convention.proposed.rejected": "Dropped; retro will not propose it again from the same evidence.",
    "decision.proposed.accepted": "Becomes a decision in effect for its feature; later plans respect it.",
    "decision.proposed.rejected": "A task to undo it is queued in the maintenance plan.",
    "decision.accepted.superseded": "Marked as no longer in effect.",
}
_EFFECT_PT = {
    "wave.draft.approved": "Todos os planos da onda são aprovados; as tasks entram na fila e rodam "
                           "na ordem mostrada, cada plano depois dos que ele depende.",
    "wave.draft.abandoned": "A onda é descartada. Os planos continuam rascunhos e podem ser aprovados sozinhos.",
    "wave.approved.abandoned": "A onda é descartada. Os planos mantêm o próprio status; o trabalho já mergeado fica na main.",
    "plan.draft.approved": "As tasks entram na fila e o runner roda elas em ordem.",
    "plan.draft.abandoned": "O plano é descartado; nada entra na fila.",
    "plan.approved.abandoned": "Nenhuma task do plano roda mais. O trabalho já mergeado fica na main.",
    "plan.held.revised": "As tasks que ainda não rodaram são trocadas pelas revisadas e o plano começa.",
    "plan.held.approved": "O plano começa como foi escrito; as notas do preflight continuam anexadas.",
    "plan.held.abandoned": "O plano é descartado; os planos que esperam por ele nunca começam.",
    "plan.blocked.approved": "Mais um smoke_test, com rodadas de correção novas.",
    "plan.blocked.done": "A feature fica pronta como está; os planos depois dela podem rodar.",
    "plan.blocked.abandoned": "O plano é descartado; os planos que esperam por ele nunca começam.",
    "task.on_hold.released": "O runner faz o merge da branch na main em seguida.",
    "task.on_hold.pending": "Volta para pendente: uma sessão nova roda de novo.",
    "task.blocked.pending": "Volta para pendente: uma sessão nova roda de novo.",
    "task.in_pr.pending": "Volta para pendente: uma sessão nova roda de novo; o pull request fica no GitHub.",
    "task.blocked.abandoned": "A task é descartada; as tasks que dependem dela nunca começam.",
    "task.paused.abandoned": "A task é descartada e a sessão e o worktree guardados não são usados de novo; "
                             "as tasks que dependem dela nunca começam.",
    "task.pending.abandoned": "A task é descartada; as tasks que dependem dela nunca começam.",
    "convention.proposed.active": "Entra em toda sessão de agente que mexe nas camadas dela.",
    "convention.proposed.rejected": "Descartada; o retro não propõe de novo com a mesma evidência.",
    "decision.proposed.accepted": "Vira uma decisão em vigor para a feature; os planos seguintes respeitam.",
    "decision.proposed.rejected": "Uma task para desfazer entra na fila no plano de manutenção.",
    "decision.accepted.superseded": "Marcada como não mais em vigor.",
}


def _group(prefix: str, texts: dict[str, str]) -> dict[str, str]:
    return {f"{prefix}.{k}": v for k, v in texts.items()}


# Texts built in Python: the settings form's errors and the words of "what changes", and the MCP tools'.
_CODE_EN = {
    "settings.required_gate_run": "Required. A gate needs a command.",
    "settings.required_gate_name": "Required. Give the gate a name.",
    "settings.name_control": "The name has a control character.",
    "settings.duplicate_name": "Duplicate name: {name}.",
    "settings.required_schedule_run": "Required. A schedule of kind command needs a command.",
    "settings.unknown_features": "Feature not in the catalog: {features}.",
    "settings.budget_positive": "Must be greater than zero.",
    "settings.required": "Required.",
    "settings.valid_nothing_saved": "Valid. Nothing was saved.",
    "settings.invalid_yaml": "Invalid YAML: {problem}",
    "settings.invalid_yaml_at": "Invalid YAML at line {line}: {problem}",
    "settings.version_unreadable": "this version does not read in the current schema and cannot be restored",
    "settings.restored_note": "Restored from v{n}",
    "changes.prev_unreadable": "the previous version does not read in the current schema",
    "changes.yes": "yes", "changes.no": "no", "changes.empty": "empty",
    "changes.new": " (new)", "changes.removed": "removed",
    "changes.timeout": "timeout",
    "changes.added": "{kind} {name} added", "changes.item_removed": "{kind} {name} removed",
    "changes.order": "{kind} order changed",
    "changes.model": "Model {role}: {field}",
    "changes.kind.gate": "Gate", "changes.kind.schedule": "Schedule", "changes.kind.check": "Check",
    "effect.replaces": " It archives #{id}, which it replaces.",
    "mcp.resolve_default": "Resolve this?",
    "mcp.review.reviewed": "Looks right", "mcp.review.reviewed_effect": "The review is closed.",
    "mcp.review.fix": "Needs a fix",
    "mcp.review.fix_effect": "Your reason becomes a fix task in the maintenance plan.",
    "mcp.paused": "Paused with the queue; resume it with queue_resume or in the UI.",
    "mcp.spec": "Spec: {text}", "mcp.worktree": "Worktree: {text}", "mcp.branch": "Branch: {text}",
    "mcp.in_pr": "Merge the pull request on GitHub: {url}",
    "mcp.plan": "Plan #{id}", "mcp.why_stopped": "Why it stopped: {text}",
    "mcp.preflight_notes": "Preflight notes: {text}",
    "mcp.revision": "Revision proposed, tasks: {titles}", "mcp.no_revision": "No revision proposed.",
    "mcp.smoke": "Last smoke_test: {text}", "mcp.no_smoke": "No smoke_test report.",
    "mcp.after_merge": "Review after merge: feature {feature} is in review_after_merge.",
    "mcp.merged_as": "Merged as {sha}; look at it with: git show {sha}",
    "mcp.gates_last": "Gates of the last run: {gates}", "mcp.gate_passed": "passed", "mcp.gate_failed": "failed",
    "mcp.left_open": "Left open at merge:",
    "mcp.conflict": "Rule conflict: the task followed one rule against another; fix the rule, or settle the decision.",
    "mcp.flags": " Flags: {flags}.",
    "mcp.exhausted": "Triage gave up: it ran out of rounds without settling this deviation; accept or reject it.",
    "mcp.decision": "Decision: {text}", "mcp.context": "Context: {text}", "mcp.consequences": "Consequences: {text}",
    "mcp.rule": "Rule: {text}", "mcp.why": "Why: {text}", "mcp.layers": "Layers: {text}", "mcp.all_layers": "all",
    "mcp.action": "Action: {label}. {effect}",
    "mcp.fix_to_queue": "Fix to queue: {reason}", "mcp.agent_reasoning": "The agent's reasoning: {note}",
}
_CODE_PT = {
    "settings.required_gate_run": "Obrigatório. Um gate precisa de um comando.",
    "settings.required_gate_name": "Obrigatório. Dê um nome ao gate.",
    "settings.name_control": "O nome tem um caractere de controle.",
    "settings.duplicate_name": "Nome repetido: {name}.",
    "settings.required_schedule_run": "Obrigatório. Uma agenda do tipo command precisa de um comando.",
    "settings.unknown_features": "Feature fora do catálogo: {features}.",
    "settings.budget_positive": "Precisa ser maior que zero.",
    "settings.required": "Obrigatório.",
    "settings.valid_nothing_saved": "Válido. Nada foi salvo.",
    "settings.invalid_yaml": "YAML inválido: {problem}",
    "settings.invalid_yaml_at": "YAML inválido na linha {line}: {problem}",
    "settings.version_unreadable": "esta versão não é lida pelo schema atual e não pode ser restaurada",
    "settings.restored_note": "Restaurada da v{n}",
    "changes.prev_unreadable": "a versão anterior não é lida pelo schema atual",
    "changes.yes": "sim", "changes.no": "não", "changes.empty": "vazio",
    "changes.new": " (novo)", "changes.removed": "removido",
    "changes.timeout": "timeout",
    "changes.added": "{kind} {name} adicionado", "changes.item_removed": "{kind} {name} removido",
    "changes.order": "Ordem de {kind} mudou",
    "changes.model": "Modelo {role}: {field}",
    "changes.kind.gate": "Gate", "changes.kind.schedule": "Agenda", "changes.kind.check": "Check",
    "effect.replaces": " Ela arquiva a #{id}, que substitui.",
    "mcp.resolve_default": "Resolver isto?",
    "mcp.review.reviewed": "Está certo", "mcp.review.reviewed_effect": "A revisão é encerrada.",
    "mcp.review.fix": "Precisa de correção",
    "mcp.review.fix_effect": "Seu motivo vira uma task de correção no plano de manutenção.",
    "mcp.paused": "Pausada junto com a fila; retome com queue_resume ou na UI.",
    "mcp.spec": "Spec: {text}", "mcp.worktree": "Worktree: {text}", "mcp.branch": "Branch: {text}",
    "mcp.in_pr": "Faça o merge do pull request no GitHub: {url}",
    "mcp.plan": "Plano #{id}", "mcp.why_stopped": "Por que parou: {text}",
    "mcp.preflight_notes": "Notas do preflight: {text}",
    "mcp.revision": "Revisão proposta, tasks: {titles}", "mcp.no_revision": "Nenhuma revisão proposta.",
    "mcp.smoke": "Último smoke_test: {text}", "mcp.no_smoke": "Nenhum relatório de smoke_test.",
    "mcp.after_merge": "Revisão depois do merge: a feature {feature} está em review_after_merge.",
    "mcp.merged_as": "Mergeado como {sha}; veja com: git show {sha}",
    "mcp.gates_last": "Gates da última execução: {gates}", "mcp.gate_passed": "passou", "mcp.gate_failed": "falhou",
    "mcp.left_open": "Ficou em aberto no merge:",
    "mcp.conflict": "Conflito de regras: a task seguiu uma regra contra outra; corrija a regra ou decida a decisão.",
    "mcp.flags": " Flags: {flags}.",
    "mcp.exhausted": "O triage desistiu: acabaram as rodadas sem resolver esta deviation; aceite ou recuse.",
    "mcp.decision": "Decisão: {text}", "mcp.context": "Contexto: {text}", "mcp.consequences": "Consequências: {text}",
    "mcp.rule": "Regra: {text}", "mcp.why": "Por quê: {text}", "mcp.layers": "Camadas: {text}", "mcp.all_layers": "todas",
    "mcp.action": "Ação: {label}. {effect}",
    "mcp.fix_to_queue": "Correção a enfileirar: {reason}", "mcp.agent_reasoning": "O raciocínio do agente: {note}",
}

EN: dict[str, str] = (_flat(_FIELD_EN, _ROLE_EN) | _group("status", _STATUS_EN) | _group("action", _ACTION_EN)
                      | _group("verb", _VERB_EN) | _group("question", _QUESTION_EN) | _group("effect", _EFFECT_EN) | _CODE_EN)
PT: dict[str, str] = (_flat(_FIELD_PT, _ROLE_PT) | _group("status", _STATUS_PT) | _group("action", _ACTION_PT)
                      | _group("verb", _VERB_PT) | _group("question", _QUESTION_PT) | _group("effect", _EFFECT_PT) | _CODE_PT)
