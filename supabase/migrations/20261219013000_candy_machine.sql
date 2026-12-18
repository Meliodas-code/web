select setval(
  pg_get_serial_sequence('public.units', 'id'),
  (select coalesce(max(id), 1) from public.units)
);

insert into public.units (nombre, nombre_en, rareza, valor, imagen, voto_base, demanda, estabilidad)
select v.nombre, v.nombre_en, v.rareza, v.valor, v.imagen, v.voto_base, v.demanda, v.estabilidad
from (
  values
    ('Candy Machine', 'Candy Machine', 'Mythic', 400, 'assets/candyM.png', 0, '2/10', 'Dropping')
) as v(nombre, nombre_en, rareza, valor, imagen, voto_base, demanda, estabilidad)
where not exists (
  select 1 from public.units u where u.nombre = v.nombre
);

insert into public.unit_votes (
  "Nombre",
  "No_Vote",
  "Strengh",
  "Velocidad",
  "Scope",
  "Summoner",
  "Fortune",
  "Power",
  "Rapid",
  "Caster 1",
  "Eficiencia",
  "HR",
  "THO",
  "Caster 2"
)
select *
from (
  values
    ('Candy Machine', 400, 425, 425, 425, 425, 580, 425, 425, 425, 425, 470, 670, 625)
) as v(
  nombre, no_vote, strengh, velocidad, scope, summoner, fortune, power, rapid,
  caster1, eficiencia, hr, tho, caster2
)
where not exists (
  select 1 from public.unit_votes uv where uv."Nombre" = v.nombre
);
