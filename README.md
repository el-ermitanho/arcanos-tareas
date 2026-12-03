# arcanos-tareas — Plan B del tablero

`tareas.json` es la **fuente de verdad** del GitHub Project «Arcanos» (#1, el-ermitanho).
Cada push a `main` hace **upsert** en el tablero: crea lo que falta, actualiza título/cuerpo
y fija Status / Prioridad / Plataforma. Reemplaza a `cargar-items.ps1`,
`ajustar-campos.ps1`, `poner-descripciones.ps1` y `poner-descripciones-drafts.ps1`.

```
tareas.json                      fuente de verdad (se genera con "exportar")
tareas.ejemplo.json              forma del archivo (valores de ejemplo)
herramientas/sync_project.py     exportar | plan | aplicar  (Python, sin dependencias)
herramientas/test_sync_project.py pruebas sin red (tablero falso)
.github/workflows/sync-project.yml
```

## Formato de cada tarea

| campo | uso |
|---|---|
| `clave` | id estable para ti (slug). Único. |
| `title` | título de la tarjeta (la carta va en el título). |
| `carta` | informativo (se deduce del título al exportar). |
| `status` / `prioridad` / `plataforma` | nombre de la opción del single-select. Vacío/`null` = no tocar. |
| `issue` | URL del issue real, o `null` si es draft. |
| `item` | id `PVTI_…` del tablero (lo llena *exportar*). Para una tarea nueva, déjalo fuera. |
| `body` | descripción (markdown). Si falta la clave, la descripción no se toca. |

**Cómo empareja:** `item` → si no, `issue` → si no (draft), título exacto (prefiere los no
archivados). Así una tarea nueva sin `item` no se duplica en el siguiente push.
**Ojo:** si cambias el título de un draft que aún no tiene `item`, se crea uno nuevo y el viejo
queda como sobrante. Ponle su `item` (sale en el log al crearlo, o corre *exportar*) antes de
renombrarlo.

## Reglas que respeta (aprendizajes)
- Lee los ítems paginados de **100 en 100** (nada del límite de 30 de `gh`).
- El cuerpo de un draft se edita con su id **`DI_`** (lo resuelve solo), no con `PVTI_`.
- Si falta una opción de un single-select, **falla y no escribe nada**: GitHub no deja
  agregar opciones. Recrea el campo a mano con todas las opciones y vuelve a correr
  *aplicar*: `tareas.json` repone los valores perdidos.
- **Nunca borra** tarjetas: las que no están en `tareas.json` solo se listan como aviso.
- No desarchiva: un ítem archivado se avisa.

## Arranque (una vez)
1. Crear secreto `PROJECT_TOKEN` (ver abajo).
2. Actions → *sync-project* → *Run workflow* con **modo = exportar** → descargar el
   artefacto `tareas-exportado` → subir ese `tareas.json` a la raíz del repo.
3. Ese push corre *aplicar* y debe decir **0 cambio(s)** (prueba de idempotencia).

Desde ahí: editas `tareas.json` (o abres PR: el PR muestra el *plan* sin escribir).

## Token
PAT **clásico** con scopes `project` + `repo` (repo: para editar título/cuerpo de issues,
también en repos privados). Lo crea y pega el usuario; nunca va en el repo.
Sin `repo`: correr con `sin_issues = true` (solo drafts y campos).

## Local (opcional)
```
python -m unittest discover -s herramientas -p "test_*.py"
GH_TOKEN=… python herramientas/sync_project.py plan
```
