-- Always DSTU: отдельная облачная схема. Выполнять целиком в Supabase SQL Editor.
-- Не импортирует локальные заметки. Не изменяет локальную схему ЛР4/ЛР6.
begin;

create schema if not exists alwaysdstu_private;
revoke all on schema alwaysdstu_private from public, anon, authenticated;

create table if not exists alwaysdstu_private.profiles (
    id uuid primary key default gen_random_uuid(),
    nickname text not null check (length(btrim(nickname)) between 1 and 50),
    created_at timestamptz not null default now()
);
create table if not exists alwaysdstu_private.devices (
    user_id uuid primary key references auth.users(id) on delete cascade,
    profile_id uuid not null references alwaysdstu_private.profiles(id),
    created_at timestamptz not null default now()
);
create index if not exists cloud_devices_profile on alwaysdstu_private.devices(profile_id);
create table if not exists alwaysdstu_private.pair_codes (
    token_hash text primary key,
    profile_id uuid not null references alwaysdstu_private.profiles(id),
    created_at timestamptz not null default now(),
    expires_at timestamptz not null,
    redeemed_by uuid
);
create index if not exists cloud_pair_profile on alwaysdstu_private.pair_codes(profile_id);
create table if not exists alwaysdstu_private.pair_attempts (
    user_id uuid primary key references auth.users(id) on delete cascade,
    window_start timestamptz not null default now(),
    attempts integer not null default 0
);
create table if not exists public.alwaysdstu_notes (
    id uuid primary key,
    owner_profile_id uuid not null references alwaysdstu_private.profiles(id),
    lesson_key text not null check (lesson_key ~ '^[0-9a-f]{64}$'),
    group_name text not null check (length(btrim(group_name)) between 1 and 50),
    lesson_date date not null,
    lesson_start time not null,
    subject text not null check (length(btrim(subject)) between 1 and 150),
    author_name text not null check (length(btrim(author_name)) between 1 and 50),
    body text not null check (length(body) <= 20000),
    revision bigint not null check (revision > 0),
    deleted boolean not null default false,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check (deleted or length(btrim(body)) > 0)
);
create index if not exists cloud_notes_group_date on public.alwaysdstu_notes(group_name, lesson_date);
create index if not exists cloud_notes_owner on public.alwaysdstu_notes(owner_profile_id);
create table if not exists alwaysdstu_private.note_operations (
    profile_id uuid not null references alwaysdstu_private.profiles(id),
    operation_id uuid not null,
    request_hash text not null,
    result jsonb not null,
    created_at timestamptz not null default now(),
    primary key (profile_id, operation_id)
);

alter table alwaysdstu_private.profiles enable row level security;
alter table alwaysdstu_private.devices enable row level security;
alter table alwaysdstu_private.pair_codes enable row level security;
alter table alwaysdstu_private.pair_attempts enable row level security;
alter table alwaysdstu_private.note_operations enable row level security;
alter table public.alwaysdstu_notes enable row level security;
revoke all on all tables in schema alwaysdstu_private from public, anon, authenticated;
revoke all on public.alwaysdstu_notes from public, anon, authenticated;
grant select on public.alwaysdstu_notes to authenticated;
drop policy if exists cloud_notes_read on public.alwaysdstu_notes;
create policy cloud_notes_read on public.alwaysdstu_notes for select to authenticated
    using ((select auth.uid()) is not null);
-- Прямой INSERT/UPDATE/DELETE запрещён даже автору: только проверенные RPC ниже.

create or replace function alwaysdstu_private.require_user() returns uuid
language plpgsql security invoker set search_path = '' as $$
declare v_user uuid := auth.uid();
begin
    if v_user is null then raise exception 'authentication_required' using errcode = '28000'; end if;
    return v_user;
end $$;

create or replace function alwaysdstu_private.profile_for(p_user uuid) returns uuid
language plpgsql security definer set search_path = '' as $$
declare v_profile uuid;
begin
    select profile_id into v_profile from alwaysdstu_private.devices where user_id = p_user;
    if v_profile is null then raise exception 'profile_required'; end if;
    return v_profile;
end $$;

create or replace function public.cloud_api_version() returns integer
language sql immutable security invoker set search_path = '' as $$ select 1 $$;

create or replace function public.cloud_bootstrap_profile(p_nickname text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare v_user uuid := alwaysdstu_private.require_user(); v_profile uuid; v_nickname text;
begin
    perform pg_advisory_xact_lock(hashtextextended('device:' || v_user::text, 0));
    select profile_id into v_profile from alwaysdstu_private.devices where user_id = v_user;
    if v_profile is null then
        if p_nickname is null or length(btrim(p_nickname)) not between 1 and 50 then
            raise exception 'invalid_nickname';
        end if;
        insert into alwaysdstu_private.profiles(nickname) values (btrim(p_nickname)) returning id into v_profile;
        insert into alwaysdstu_private.devices(user_id, profile_id) values (v_user, v_profile);
    end if;
    -- Повторный запуск со старым локальным ником не перезаписывает облачный.
    select nickname into v_nickname from alwaysdstu_private.profiles where id = v_profile;
    return jsonb_build_object('profile_id', v_profile, 'nickname', v_nickname);
end $$;

create or replace function public.cloud_set_nickname(p_nickname text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare v_user uuid := alwaysdstu_private.require_user(); v_profile uuid;
begin
    perform pg_advisory_xact_lock(hashtextextended('device:' || v_user::text, 0));
    v_profile := alwaysdstu_private.profile_for(v_user);
    if p_nickname is null or length(btrim(p_nickname)) not between 1 and 50 then raise exception 'invalid_nickname'; end if;
    update alwaysdstu_private.profiles set nickname = btrim(p_nickname) where id = v_profile;
    return jsonb_build_object('profile_id', v_profile, 'nickname', btrim(p_nickname));
end $$;

create or replace function public.cloud_create_pair_code() returns jsonb
language plpgsql security definer set search_path = '' as $$
declare v_user uuid := alwaysdstu_private.require_user(); v_profile uuid; v_token text; v_expires timestamptz;
begin
    perform pg_advisory_xact_lock(hashtextextended('device:' || v_user::text, 0));
    v_profile := alwaysdstu_private.profile_for(v_user);
    perform pg_advisory_xact_lock(hashtextextended('pair:' || v_profile::text, 0));
    if exists (select 1 from alwaysdstu_private.pair_codes where profile_id = v_profile
               and created_at > now() - interval '1 minute') then raise exception 'pair_creation_rate_limit'; end if;
    update alwaysdstu_private.pair_codes set expires_at = now() where profile_id = v_profile and redeemed_by is null;
    -- 32 hex-символа UUIDv4, не угадываемый шестизначный PIN. В БД только хеш.
    v_token := replace(gen_random_uuid()::text, '-', '');
    v_expires := now() + interval '10 minutes';
    insert into alwaysdstu_private.pair_codes(token_hash, profile_id, expires_at)
        values (encode(sha256(convert_to(v_token, 'UTF8')), 'hex'), v_profile, v_expires);
    return jsonb_build_object('code', v_token, 'expires_at', v_expires);
end $$;

create or replace function public.cloud_redeem_pair_code(p_code text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
    v_user uuid := alwaysdstu_private.require_user(); v_profile uuid;
    v_pair alwaysdstu_private.pair_codes%rowtype; v_attempts integer; v_name text;
begin
    perform pg_advisory_xact_lock(hashtextextended('device:' || v_user::text, 0));
    v_profile := alwaysdstu_private.profile_for(v_user);
    insert into alwaysdstu_private.pair_attempts(user_id) values (v_user) on conflict do nothing;
    update alwaysdstu_private.pair_attempts set
        attempts = case when window_start < now() - interval '10 minutes' then 1 else attempts + 1 end,
        window_start = case when window_start < now() - interval '10 minutes' then now() else window_start end
        where user_id = v_user returning attempts into v_attempts;
    -- JSON-ошибка, а не EXCEPTION: счётчик неверных попыток не откатывается.
    if v_attempts > 10 then return jsonb_build_object('ok', false, 'code', 'pair_rate_limit'); end if;
    select * into v_pair from alwaysdstu_private.pair_codes
        where token_hash = encode(sha256(convert_to(lower(replace(btrim(p_code), '-', '')), 'UTF8')), 'hex') for update;
    if not found or (v_pair.redeemed_by is not null and v_pair.redeemed_by <> v_user) then
        return jsonb_build_object('ok', false, 'code', 'invalid_pair_code');
    end if;
    if v_pair.redeemed_by = v_user and v_pair.profile_id = v_profile then
        select nickname into v_name from alwaysdstu_private.profiles where id = v_profile;
        return jsonb_build_object('ok', true, 'profile_id', v_profile, 'nickname', v_name);
    end if;
    if v_pair.expires_at <= now() then return jsonb_build_object('ok', false, 'code', 'invalid_pair_code'); end if;
    if v_profile <> v_pair.profile_id and (
        exists (select 1 from public.alwaysdstu_notes where owner_profile_id = v_profile) or
        exists (select 1 from alwaysdstu_private.devices where profile_id = v_profile and user_id <> v_user)
    ) then return jsonb_build_object('ok', false, 'code', 'device_profile_not_empty'); end if;
    -- Старые коды оставляемого пустого профиля больше не действуют.
    if v_profile <> v_pair.profile_id then
        update alwaysdstu_private.pair_codes set expires_at = now() where profile_id = v_profile and redeemed_by is null;
    end if;
    update alwaysdstu_private.devices set profile_id = v_pair.profile_id where user_id = v_user;
    update alwaysdstu_private.pair_codes set redeemed_by = v_user where token_hash = v_pair.token_hash;
    select nickname into v_name from alwaysdstu_private.profiles where id = v_pair.profile_id;
    return jsonb_build_object('ok', true, 'profile_id', v_pair.profile_id, 'nickname', v_name);
end $$;

create or replace function public.cloud_list_notes(p_group_name text, p_month date) returns jsonb
language plpgsql security definer set search_path = '' as $$
begin
    perform alwaysdstu_private.require_user();
    if p_month is null or extract(day from p_month) <> 1 then raise exception 'month_must_start_on_first_day'; end if;
    -- Полный месячный снимок в одной транзакции: нет пропусков из-за курсора времени.
    -- Tombstone нужен другим устройствам, чтобы узнать об удалении.
    return coalesce((select jsonb_agg(to_jsonb(n) order by n.lesson_date, n.lesson_start, n.id)
        from public.alwaysdstu_notes n where n.group_name = p_group_name
        and n.lesson_date >= p_month and n.lesson_date < p_month + interval '1 month'), '[]'::jsonb);
end $$;

create or replace function public.cloud_put_note(
    p_operation_id uuid, p_note_id uuid, p_expected_revision bigint,
    p_lesson_key text, p_group_name text, p_lesson_date date, p_lesson_start time,
    p_subject text, p_body text, p_deleted boolean default false
) returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    v_user uuid := alwaysdstu_private.require_user(); v_profile uuid; v_hash text; v_result jsonb;
    v_op alwaysdstu_private.note_operations%rowtype; v_note public.alwaysdstu_notes%rowtype; v_name text;
begin
    perform pg_advisory_xact_lock(hashtextextended('device:' || v_user::text, 0));
    v_profile := alwaysdstu_private.profile_for(v_user);
    if p_operation_id is null or p_note_id is null or p_expected_revision is null or p_expected_revision < 0
       or p_deleted is null then raise exception 'invalid_operation'; end if;
    v_hash := encode(sha256(convert_to(jsonb_build_array(p_note_id, p_expected_revision, p_lesson_key,
        p_group_name, p_lesson_date, p_lesson_start, p_subject, p_body, p_deleted)::text, 'UTF8')), 'hex');
    perform pg_advisory_xact_lock(hashtextextended('op:' || v_profile::text || ':' || p_operation_id::text, 0));
    select * into v_op from alwaysdstu_private.note_operations
        where profile_id = v_profile and operation_id = p_operation_id;
    if found then
        if v_op.request_hash <> v_hash then raise exception 'operation_id_reused'; end if;
        return v_op.result;
    end if;
    perform pg_advisory_xact_lock(hashtextextended('note:' || p_note_id::text, 0));
    select * into v_note from public.alwaysdstu_notes where id = p_note_id for update;
    if found then
        if v_note.owner_profile_id <> v_profile then return jsonb_build_object('ok', false, 'code', 'forbidden'); end if;
        if v_note.revision <> p_expected_revision then
            return jsonb_build_object('ok', false, 'code', 'conflict', 'note', to_jsonb(v_note));
        end if;
        if v_note.deleted then return jsonb_build_object('ok', false, 'code', 'deleted', 'note', to_jsonb(v_note)); end if;
        if (v_note.lesson_key, v_note.group_name, v_note.lesson_date, v_note.lesson_start, v_note.subject)
            is distinct from (p_lesson_key, p_group_name, p_lesson_date, p_lesson_start, p_subject) then
            raise exception 'note_target_is_immutable';
        end if;
    elsif p_expected_revision <> 0 or p_deleted then
        return jsonb_build_object('ok', false, 'code', 'not_found');
    end if;
    if not p_deleted and (p_body is null or length(btrim(p_body)) not between 1 and 20000) then
        raise exception 'invalid_note_body';
    end if;
    select nickname into v_name from alwaysdstu_private.profiles where id = v_profile;
    if v_note.id is null then
        insert into public.alwaysdstu_notes(id, owner_profile_id, lesson_key, group_name, lesson_date,
            lesson_start, subject, author_name, body, revision)
            values (p_note_id, v_profile, p_lesson_key, btrim(p_group_name), p_lesson_date,
                    p_lesson_start, btrim(p_subject), v_name, btrim(p_body), 1) returning * into v_note;
    else
        update public.alwaysdstu_notes set body = case when p_deleted then '' else btrim(p_body) end,
            deleted = p_deleted, revision = revision + 1, author_name = v_name, updated_at = clock_timestamp()
            where id = p_note_id returning * into v_note;
    end if;
    v_result := jsonb_build_object('ok', true, 'note', to_jsonb(v_note));
    insert into alwaysdstu_private.note_operations(profile_id, operation_id, request_hash, result)
        values (v_profile, p_operation_id, v_hash, v_result);
    return v_result;
end $$;

-- Все вспомогательные функции приватны. У публичных функций явные GRANT.
revoke all on all functions in schema alwaysdstu_private from public, anon, authenticated;
revoke all on function public.cloud_api_version() from public, anon, authenticated;
revoke all on function public.cloud_bootstrap_profile(text) from public, anon, authenticated;
revoke all on function public.cloud_set_nickname(text) from public, anon, authenticated;
revoke all on function public.cloud_create_pair_code() from public, anon, authenticated;
revoke all on function public.cloud_redeem_pair_code(text) from public, anon, authenticated;
revoke all on function public.cloud_list_notes(text, date) from public, anon, authenticated;
revoke all on function public.cloud_put_note(uuid, uuid, bigint, text, text, date, time, text, text, boolean)
    from public, anon, authenticated;
grant execute on function public.cloud_api_version() to anon, authenticated;
grant execute on function public.cloud_bootstrap_profile(text), public.cloud_set_nickname(text),
    public.cloud_create_pair_code(), public.cloud_redeem_pair_code(text), public.cloud_list_notes(text, date),
    public.cloud_put_note(uuid, uuid, bigint, text, text, date, time, text, text, boolean) to authenticated;
notify pgrst, 'reload schema';
commit;
