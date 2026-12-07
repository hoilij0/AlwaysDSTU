-- Сначала в Storage создать PRIVATE bucket alwaysdstu-note-images:
-- max file size 1 MiB (1048576 bytes), allowed MIME image/jpeg.
-- Затем выполнить этот файл целиком. Старые заметки не меняются.
begin;
do $$ begin
    if not exists (select 1 from storage.buckets where id='alwaysdstu-note-images' and not public
                   and file_size_limit between 1000000 and 1048576 and allowed_mime_types=array['image/jpeg']::text[]) then
        raise exception 'Create private bucket alwaysdstu-note-images: max size 1048576, MIME image/jpeg';
    end if;
end $$;

create table if not exists public.alwaysdstu_note_images (
    id uuid primary key,
    note_id uuid not null references public.alwaysdstu_notes(id),
    owner_profile_id uuid not null references alwaysdstu_private.profiles(id),
    object_name text not null unique,
    sha256 text not null check (sha256 ~ '^[0-9a-f]{64}$'),
    byte_size integer not null check(byte_size between 1 and 1048576),
    width integer not null check(width between 1 and 1600),
    height integer not null check(height between 1 and 1600),
    ready boolean not null default false,
    deleted boolean not null default false,
    created_at timestamptz not null default now()
);
create index if not exists cloud_images_note on public.alwaysdstu_note_images(note_id);
alter table public.alwaysdstu_note_images enable row level security;
revoke all on public.alwaysdstu_note_images from public, anon, authenticated;
grant select on public.alwaysdstu_note_images to authenticated;

create or replace function public.cloud_image_api_version() returns integer
language sql immutable set search_path='' as $$ select 1 $$;

create or replace function public.cloud_begin_image(p_id uuid,p_note_id uuid,p_sha256 text,p_byte_size integer,p_width integer,p_height integer)
returns jsonb language plpgsql security definer set search_path='' as $$
declare v_profile uuid := alwaysdstu_private.profile_for(alwaysdstu_private.require_user());
    v_note public.alwaysdstu_notes%rowtype; v_image public.alwaysdstu_note_images%rowtype;
begin
    select * into v_note from public.alwaysdstu_notes where id=p_note_id for update;
    if not found or v_note.owner_profile_id<>v_profile or v_note.deleted then raise exception 'image_note_not_owned'; end if;
    select * into v_image from public.alwaysdstu_note_images where id=p_id;
    if found then
        if (v_image.note_id,v_image.owner_profile_id,v_image.sha256,v_image.byte_size,v_image.width,v_image.height)
           is distinct from (p_note_id,v_profile,p_sha256,p_byte_size,p_width,p_height) then raise exception 'image_id_reused'; end if;
        return to_jsonb(v_image);
    end if;
    if (select count(*) from public.alwaysdstu_note_images where note_id=p_note_id and not deleted)>=3 then
        raise exception 'image_limit_reached';
    end if;
    insert into public.alwaysdstu_note_images(id,note_id,owner_profile_id,object_name,sha256,byte_size,width,height)
    values(p_id,p_note_id,v_profile,v_profile::text||'/'||p_note_id::text||'/'||p_id::text||'.jpg',p_sha256,p_byte_size,p_width,p_height)
    returning * into v_image;
    return to_jsonb(v_image);
end $$;

create or replace function public.cloud_finish_image(p_id uuid) returns jsonb
language plpgsql security definer set search_path='' as $$
declare v_profile uuid := alwaysdstu_private.profile_for(alwaysdstu_private.require_user());
    v_image public.alwaysdstu_note_images%rowtype; v_meta jsonb;
begin
    perform 1 from public.alwaysdstu_notes n join public.alwaysdstu_note_images i on i.note_id=n.id
      where i.id=p_id and i.owner_profile_id=v_profile and not n.deleted for update of n;
    if not found then raise exception 'image_not_owned_or_deleted'; end if;
    select * into v_image from public.alwaysdstu_note_images
      where id=p_id and owner_profile_id=v_profile and not deleted for update;
    if not found then raise exception 'image_not_owned_or_deleted'; end if;
    select metadata into v_meta from storage.objects where bucket_id='alwaysdstu-note-images' and name=v_image.object_name;
    if v_meta is null or (v_meta->>'size')::bigint is distinct from v_image.byte_size::bigint
       or v_meta->>'mimetype' is distinct from 'image/jpeg' then raise exception 'image_upload_incomplete'; end if;
    update public.alwaysdstu_note_images set ready=true where id=p_id returning * into v_image;
    return to_jsonb(v_image);
end $$;

create or replace function public.cloud_delete_image(p_id uuid) returns jsonb
language plpgsql security definer set search_path='' as $$
declare v_profile uuid := alwaysdstu_private.profile_for(alwaysdstu_private.require_user()); v_image public.alwaysdstu_note_images%rowtype;
begin
    select * into v_image from public.alwaysdstu_note_images where id=p_id for update;
    if not found then return jsonb_build_object('ok',false,'code','image_not_found'); end if;
    if v_image.owner_profile_id<>v_profile then raise exception 'image_not_owned'; end if;
    update public.alwaysdstu_note_images set deleted=true where id=p_id returning * into v_image;
    -- Физический файл удалять ТОЛЬКО Storage API, не DELETE FROM storage.objects.
    return to_jsonb(v_image);
end $$;

create or replace function public.cloud_list_images(p_group_name text,p_month date) returns jsonb
language plpgsql security definer set search_path='' as $$
declare v_profile uuid := alwaysdstu_private.profile_for(alwaysdstu_private.require_user());
begin
    if p_month is null or extract(day from p_month)<>1 then raise exception 'month_must_start_on_first_day'; end if;
    return coalesce((select jsonb_agg(to_jsonb(i) order by i.created_at,i.id)
      from public.alwaysdstu_note_images i join public.alwaysdstu_notes n on n.id=i.note_id
      where n.group_name=p_group_name and n.lesson_date>=p_month and n.lesson_date<p_month+interval '1 month'
      and (i.ready or i.deleted or i.owner_profile_id=v_profile)), '[]'::jsonb);
end $$;

create or replace function public.cloud_image_object_access(p_name text,p_mode text) returns boolean
language plpgsql stable security definer set search_path='' as $$
declare v_user uuid := auth.uid(); v_profile uuid;
begin
    if v_user is null then return false; end if;
    select profile_id into v_profile from alwaysdstu_private.devices where user_id=v_user;
    return exists(select 1 from public.alwaysdstu_note_images i join public.alwaysdstu_notes n on n.id=i.note_id
      where i.object_name=p_name and case p_mode
        when 'read' then (i.owner_profile_id=v_profile or (i.ready and not i.deleted and not n.deleted))
        when 'insert' then (i.owner_profile_id=v_profile and not i.ready and not i.deleted and not n.deleted)
        when 'delete' then i.owner_profile_id=v_profile else false end);
end $$;

drop policy if exists cloud_images_read on public.alwaysdstu_note_images;
create policy cloud_images_read on public.alwaysdstu_note_images for select to authenticated
 using ((select auth.uid()) is not null and (ready or deleted or public.cloud_image_object_access(object_name,'delete')));
drop policy if exists alwaysdstu_image_read on storage.objects;
drop policy if exists alwaysdstu_image_insert on storage.objects;
drop policy if exists alwaysdstu_image_delete on storage.objects;
create policy alwaysdstu_image_read on storage.objects for select to authenticated
 using(bucket_id='alwaysdstu-note-images' and public.cloud_image_object_access(name,'read'));
create policy alwaysdstu_image_insert on storage.objects for insert to authenticated
 with check(bucket_id='alwaysdstu-note-images' and public.cloud_image_object_access(name,'insert'));
create policy alwaysdstu_image_delete on storage.objects for delete to authenticated
 using(bucket_id='alwaysdstu-note-images' and public.cloud_image_object_access(name,'delete'));
-- UPDATE/upsert не разрешены: байты по UUID неизменяемы.

create or replace function alwaysdstu_private.tombstone_note_images() returns trigger
language plpgsql security definer set search_path='' as $$
begin
    update public.alwaysdstu_note_images set deleted=true where note_id=new.id;
    return new;
end $$;
drop trigger if exists tombstone_note_images on public.alwaysdstu_notes;
create trigger tombstone_note_images after update of deleted on public.alwaysdstu_notes
 for each row when(new.deleted and not old.deleted) execute function alwaysdstu_private.tombstone_note_images();
revoke all on function alwaysdstu_private.tombstone_note_images() from public,anon,authenticated;
revoke all on function public.cloud_image_api_version(),public.cloud_begin_image(uuid,uuid,text,integer,integer,integer),
 public.cloud_finish_image(uuid),public.cloud_delete_image(uuid),public.cloud_list_images(text,date),public.cloud_image_object_access(text,text)
 from public,anon,authenticated;
grant execute on function public.cloud_image_api_version() to anon,authenticated;
grant execute on function public.cloud_begin_image(uuid,uuid,text,integer,integer,integer),public.cloud_finish_image(uuid),
 public.cloud_delete_image(uuid),public.cloud_list_images(text,date),public.cloud_image_object_access(text,text) to authenticated;
notify pgrst,'reload schema';
commit;
