-- Не миграция. Выполнять целиком в SQL Editor от имени администратора проекта.
-- Только чтение настроек и счётчиков. Тексты, ключи и идентификаторы не выводятся.
begin read only;
set local statement_timeout = '15s';
with tables as (
    select n.nspname || '.' || c.relname as name, c.oid, c.relrowsecurity as rls
    from pg_class c join pg_namespace n on c.relnamespace = n.oid
    where c.relkind = 'r' and (
        (n.nspname = 'public' and c.relname in ('alwaysdstu_notes','alwaysdstu_note_images'))
        or n.nspname = 'alwaysdstu_private'
        or (n.nspname = 'storage' and c.relname = 'objects')
    )
), checks as (
    select name as item, jsonb_build_object(
        'rls', rls,
        'anon_select_grant', has_table_privilege('anon', oid, 'select'),
        'authenticated_select_grant', has_table_privilege('authenticated', oid, 'select'),
        'authenticated_any_write_grant', has_table_privilege('authenticated', oid, 'insert,update,delete')
    ) as details from tables
    union all
    select 'policy ' || schemaname || '.' || tablename || '.' || policyname,
           jsonb_build_object('roles', roles, 'command', cmd, 'mode', permissive,
                              'using', qual, 'check', with_check)
    from pg_policies where
        (schemaname = 'public' and tablename in ('alwaysdstu_notes','alwaysdstu_note_images'))
        or (schemaname = 'storage' and tablename = 'objects')
    union all
    select 'image_bucket', coalesce((
        select jsonb_build_object('public', b.public, 'file_size_limit', b.file_size_limit,
                                  'allowed_mime_types', b.allowed_mime_types)
        from storage.buckets b where b.id = 'alwaysdstu-note-images'
    ), '{"missing":true}'::jsonb)
    union all
    select 'private_history', jsonb_build_object(
        'operations_with_text', count(*) filter (where coalesce(result #>> '{note,body}', '') <> ''),
        'with_text_older_than_30_days', count(*) filter (
            where created_at < now() - interval '30 days' and coalesce(result #>> '{note,body}', '') <> '')
    ) from alwaysdstu_private.note_operations
)
select item, details from checks order by item;
commit;
