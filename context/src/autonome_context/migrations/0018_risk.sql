-- The risks of a project: proposed by an agent, adopted by the human (proposed -> active).
alter table document drop constraint document_type_check;
alter table document add constraint document_type_check check (type in
    ('plan', 'task', 'handoff', 'decision', 'convention', 'gate_config', 'design', 'feature_doc', 'wave', 'backlog', 'risk'));
