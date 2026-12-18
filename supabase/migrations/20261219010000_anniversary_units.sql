-- Nuevas unidades de aniversario (valor 0: rellenar en el dashboard).
insert into public.units (nombre, nombre_en, rareza, valor, imagen, voto_base, demanda, estabilidad)
select v.nombre, v.nombre_en, v.rareza, v.valor, v.imagen, v.voto_base, v.demanda, v.estabilidad
from (
  values
    ('Todo Aniversario', 'Anniversary Todo', 'Aniversary', 0, 'assets/todoAniv.png', 0, null::text, 'Stable'),
    ('Pista Aniversario', 'Anniversary Floor', 'Aniversary', 0, 'assets/floorAniv.png', 0, null::text, 'Stable'),
    ('Yuta Aniversario', 'Anniversary Yuta', 'Aniversary', 0, 'assets/yutaAniv.png', 0, null::text, 'Stable')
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
select v.nombre, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
from (
  values
    ('Todo Aniversario'),
    ('Pista Aniversario'),
    ('Yuta Aniversario')
) as v(nombre)
where not exists (
  select 1 from public.unit_votes uv where uv."Nombre" = v.nombre
);
