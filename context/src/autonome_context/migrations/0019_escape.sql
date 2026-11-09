-- What got past: a fix born after the merge, tied to the risks it touches and to where it came from.
alter table document drop constraint document_type_check;
alter table document add constraint document_type_check check (type in
    ('plan', 'task', 'handoff', 'decision', 'convention', 'gate_config', 'design', 'feature_doc', 'wave', 'backlog', 'risk', 'escape'));
