-- La secuencia de id estaba por debajo del máximo (error units_pkey id=70).
select setval(
  pg_get_serial_sequence('public.units', 'id'),
  (select coalesce(max(id), 1) from public.units)
);

insert into public.units (nombre, nombre_en, rareza, valor, imagen, voto_base, demanda, estabilidad)
select v.nombre, v.nombre_en, v.rareza, v.valor, v.imagen, v.voto_base, v.demanda, v.estabilidad
from (
  values
    ('Todo Aniversario', 'Anniversary Todo', 'Mythic', 5, 'assets/todoAniv.png', 0, '1/10', 'Stable'),
    ('Pista de baile', 'Dance Floor', 'Mythic', 10, 'assets/floorAniv.png', 0, '1/10', 'Stable'),
    ('Yuta Aniversario', 'Anniversary Yuta', 'Aniversary', 35, 'assets/yutaAniv.png', 0, '1/10', 'Dropping')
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
    ('Todo Aniversario', 5, 13, 13, 13, 13, 13, 13, 13, 13, 13, 75, 275, 13),
    ('Pista de baile', 10, 15, 15, 15, 15, 15, 15, 15, 15, 15, 80, 280, 15),
    ('Yuta Aniversario', 35, 50, 50, 50, 50, 50, 50, 50, 50, 50, 105, 305, 50)
) as v(
  nombre, no_vote, strengh, velocidad, scope, summoner, fortune, power, rapid,
  caster1, eficiencia, hr, tho, caster2
)
where not exists (
  select 1 from public.unit_votes uv where uv."Nombre" = v.nombre
);
