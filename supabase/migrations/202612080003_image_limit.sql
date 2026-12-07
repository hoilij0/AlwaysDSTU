-- Повышение лимита до 15 фото. Выполнить после 202612070002_note_images.sql.
-- Существующие фото, bucket, политики доступа и формат API не меняются.
begin;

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
    -- Блокировка родительской заметки сериализует добавления с разных устройств.
    if (select count(*) from public.alwaysdstu_note_images where note_id=p_note_id and not deleted)>=15 then
        raise exception 'image_limit_reached';
    end if;
    insert into public.alwaysdstu_note_images(id,note_id,owner_profile_id,object_name,sha256,byte_size,width,height)
    values(p_id,p_note_id,v_profile,v_profile::text||'/'||p_note_id::text||'/'||p_id::text||'.jpg',p_sha256,p_byte_size,p_width,p_height)
    returning * into v_image;
    return to_jsonb(v_image);
end $$;

create or replace function public.cloud_image_limits() returns jsonb
language sql immutable set search_path='' as $$ select jsonb_build_object('max_images',15) $$;
revoke all on function public.cloud_image_limits() from public,anon,authenticated;
grant execute on function public.cloud_image_limits() to authenticated;
revoke all on function public.cloud_begin_image(uuid,uuid,text,integer,integer,integer) from public,anon,authenticated;
grant execute on function public.cloud_begin_image(uuid,uuid,text,integer,integer,integer) to authenticated;
notify pgrst,'reload schema';
commit;
