#!/usr/bin/env python3
"""Plan B del tablero Arcanos: tareas.json -> GitHub Project v2 (upsert).

Modos:
  exportar  Lee el tablero y escribe un tareas.json (arranque / respaldo).
  plan      Compara tareas.json con el tablero y muestra los cambios (no escribe).
  aplicar   Igual que plan, y ademas ejecuta los cambios.

Solo libreria estandar. Token en GH_TOKEN (PAT clasico: project + repo).

Reglas aprendidas (ver claude/tablero-github.md):
  - Los items se leen paginados de 100 en 100 (no los 30 por defecto de gh).
  - El cuerpo de un DRAFT se edita con su id DI_ (DraftIssue), no con PVTI_.
  - Un single-select no admite agregar opciones por API: si falta una opcion,
    el script falla y explica; nunca borra campos por su cuenta.
  - Nunca borra items: los que estan en el tablero y no en tareas.json
    solo se reportan.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
import urllib.request
from typing import Callable

GQL = Callable[[str, dict], dict]

CAMPOS_POR_DEFECTO = {"status": "Status", "prioridad": "Prioridad", "plataforma": "Plataforma"}

# ---------------------------------------------------------------- GraphQL

Q_CAMPOS = """
query($owner:String!, $numero:Int!) {
  user(login:$owner) { projectV2(number:$numero) {
    id
    fields(first:50) { nodes {
      ... on ProjectV2SingleSelectField { id name options { id name } }
      ... on ProjectV2FieldCommon { id name }
    } }
  } }
}"""

Q_ITEMS = """
query($owner:String!, $numero:Int!, $after:String) {
  user(login:$owner) { projectV2(number:$numero) {
    items(first:100, after:$after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id
        isArchived
        fieldValues(first:50) { nodes {
          ... on ProjectV2ItemFieldSingleSelectValue {
            name
            field { ... on ProjectV2FieldCommon { name } }
          }
        } }
        content {
          __typename
          ... on DraftIssue  { id title body }
          ... on Issue       { id title body url }
          ... on PullRequest { id title body url }
        }
      }
    }
  } }
}"""

Q_RECURSO = """
query($url:URI!) { resource(url:$url) {
  __typename
  ... on Issue       { id title body url }
  ... on PullRequest { id title body url }
} }"""

M_CREAR_DRAFT = """
mutation($p:ID!, $t:String!, $b:String) {
  addProjectV2DraftIssue(input:{projectId:$p, title:$t, body:$b}) {
    projectItem { id content { ... on DraftIssue { id } } }
  }
}"""

M_AGREGAR = """
mutation($p:ID!, $c:ID!) {
  addProjectV2ItemById(input:{projectId:$p, contentId:$c}) { item { id } }
}"""

M_EDITAR_DRAFT = """
mutation($d:ID!, $t:String, $b:String) {
  updateProjectV2DraftIssue(input:{draftIssueId:$d, title:$t, body:$b}) { draftIssue { id } }
}"""

M_EDITAR_ISSUE = """
mutation($i:ID!, $t:String, $b:String) {
  updateIssue(input:{id:$i, title:$t, body:$b}) { issue { id } }
}"""

M_EDITAR_PR = """
mutation($i:ID!, $t:String, $b:String) {
  updatePullRequest(input:{pullRequestId:$i, title:$t, body:$b}) { pullRequest { id } }
}"""

M_CAMPO = """
mutation($p:ID!, $i:ID!, $f:ID!, $o:String!) {
  updateProjectV2ItemFieldValue(input:{projectId:$p, itemId:$i, fieldId:$f,
    value:{singleSelectOptionId:$o}}) { projectV2Item { id } }
}"""


def gql_http(token: str) -> GQL:
    def llamar(query: str, variables: dict) -> dict:
        cuerpo = json.dumps({"query": query, "variables": variables}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.github.com/graphql",
            data=cuerpo,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                     "User-Agent": "arcanos-tareas-sync"},
        )
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
        if res.get("errors"):
            raise RuntimeError("GraphQL: " + "; ".join(e.get("message", "?") for e in res["errors"]))
        return res["data"]
    return llamar


# ---------------------------------------------------------------- utilidades puras

def norm_texto(s: str | None) -> str:
    return (s or "").replace("\r\n", "\n").rstrip()


def slug(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
    return t[:60].rstrip("-") or "tarea"


def carta_de_titulo(titulo: str) -> str | None:
    """'0 · El Mazo — OTA: ...' -> '0 · El Mazo'. La carta va en el titulo."""
    for sep in (" — ", " - "):
        if sep in titulo:
            cabeza = titulo.split(sep, 1)[0].strip()
            return cabeza or None
    return None


def buscar_opcion(opciones: dict[str, str], nombre: str) -> str | None:
    if nombre in opciones:
        return opciones[nombre]
    clave = nombre.strip().casefold()
    for n, oid in opciones.items():
        if n.strip().casefold() == clave:
            return oid
    return None


# ---------------------------------------------------------------- lectura del tablero

def normalizar_item(nodo: dict) -> dict:
    c = nodo.get("content") or {}
    valores = {}
    for fv in (nodo.get("fieldValues") or {}).get("nodes", []):
        if fv and fv.get("field") and "name" in fv:
            valores[fv["field"]["name"]] = fv["name"]
    return {
        "item": nodo["id"],
        "archivado": bool(nodo.get("isArchived")),
        "tipo": c.get("__typename"),
        "content_id": c.get("id"),
        "url": c.get("url"),
        "title": c.get("title") or "",
        "body": c.get("body") or "",
        "valores": valores,
    }


def leer_tablero(gql: GQL, owner: str, numero: int) -> dict:
    d = gql(Q_CAMPOS, {"owner": owner, "numero": numero})
    proj = (d.get("user") or {}).get("projectV2")
    if not proj:
        raise RuntimeError(f"No encuentro el Project #{numero} de {owner} (token sin scope 'project'?)")
    campos = {}
    for f in proj["fields"]["nodes"]:
        if f and "name" in f:
            campos[f["name"]] = {"id": f["id"],
                                 "opciones": {o["name"]: o["id"] for o in f.get("options") or []},
                                 "single_select": "options" in f}
    items, after = [], None
    while True:
        d = gql(Q_ITEMS, {"owner": owner, "numero": numero, "after": after})
        pag = d["user"]["projectV2"]["items"]
        items += [normalizar_item(n) for n in pag["nodes"] if n]
        if not pag["pageInfo"]["hasNextPage"]:
            break
        after = pag["pageInfo"]["endCursor"]
    return {"project_id": proj["id"], "campos": campos, "items": items}


# ---------------------------------------------------------------- validacion

def validar(data: dict, campos_tablero: dict) -> list[str]:
    errores = []
    mapa = data.get("campos") or CAMPOS_POR_DEFECTO
    tareas = data.get("tareas")
    if not isinstance(tareas, list):
        return ["tareas.json: falta la lista 'tareas'"]
    vistas_clave, vistas_url, vistas_item = set(), set(), set()
    for i, t in enumerate(tareas):
        donde = f"tareas[{i}] ({t.get('clave', '?')})"
        for req in ("clave", "title"):
            if not str(t.get(req) or "").strip():
                errores.append(f"{donde}: falta '{req}'")
        for nombre, conj in (("clave", vistas_clave), ("issue", vistas_url), ("item", vistas_item)):
            v = t.get(nombre)
            if v:
                if v in conj:
                    errores.append(f"{donde}: '{nombre}' repetido: {v}")
                conj.add(v)
        if t.get("item") and not str(t["item"]).startswith("PVTI_"):
            errores.append(f"{donde}: 'item' debe ser un id PVTI_ (el DI_ se resuelve solo)")
        for clave_json, campo in mapa.items():
            valor = t.get(clave_json)
            if valor in (None, ""):
                continue
            info = campos_tablero.get(campo)
            if not info:
                errores.append(f"{donde}: el tablero no tiene el campo '{campo}'")
            elif not info["single_select"]:
                errores.append(f"{donde}: '{campo}' no es single-select")
            elif buscar_opcion(info["opciones"], valor) is None:
                errores.append(
                    f"{donde}: '{campo}' no tiene la opcion '{valor}' "
                    f"(hay: {', '.join(info['opciones'])}). GitHub no deja agregar opciones: "
                    f"recrea el campo a mano con todas las opciones y vuelve a correr 'aplicar' "
                    f"(tareas.json repone los valores).")
    return errores


# ---------------------------------------------------------------- emparejar y planear

def emparejar(tareas: list[dict], items: list[dict]) -> tuple[list[tuple[dict, dict | None]], list[dict], list[str]]:
    por_item = {it["item"]: it for it in items}
    por_url = {it["url"]: it for it in items if it["url"]}
    drafts_por_titulo: dict[str, list[dict]] = {}
    for it in items:
        if it["tipo"] == "DraftIssue":
            drafts_por_titulo.setdefault(it["title"].strip(), []).append(it)

    pares, usados, avisos = [], set(), []
    for t in tareas:
        it = None
        if t.get("item"):
            it = por_item.get(t["item"])
            if it is None:
                avisos.append(f"{t['clave']}: item {t['item']} ya no esta en el tablero; se buscara por issue/titulo")
        if it is None and t.get("issue"):
            it = por_url.get(t["issue"])
        if it is None and not t.get("issue"):
            cands = [c for c in drafts_por_titulo.get(t["title"].strip(), []) if c["item"] not in usados]
            cands.sort(key=lambda c: c["archivado"])  # activos primero
            if len(cands) > 1:
                avisos.append(f"{t['clave']}: {len(cands)} drafts con el mismo titulo; uso el primero")
            it = cands[0] if cands else None
        if it is not None:
            if it["item"] in usados:
                raise RuntimeError(f"{t['clave']}: el item {it['item']} ya lo reclamo otra tarea")
            usados.add(it["item"])
            if it["archivado"]:
                avisos.append(f"{t['clave']}: el item esta ARCHIVADO en el tablero (no se desarchiva)")
        pares.append((t, it))
    sobrantes = [it for it in items if it["item"] not in usados and not it["archivado"]]
    return pares, sobrantes, avisos


def cambios_de_campos(t: dict, it: dict | None, tablero: dict, mapa: dict) -> list[dict]:
    ops = []
    for clave_json, campo in mapa.items():
        deseado = t.get(clave_json)
        if deseado in (None, ""):
            continue
        actual = (it or {}).get("valores", {}).get(campo)
        if actual is not None and actual.strip().casefold() == str(deseado).strip().casefold():
            continue
        info = tablero["campos"][campo]
        ops.append({"tipo": "campo", "campo": campo, "field_id": info["id"],
                    "option_id": buscar_opcion(info["opciones"], deseado),
                    "de": actual, "a": deseado})
    return ops


def planear(data: dict, tablero: dict, resolver: Callable[[str], dict], sync_issues: bool = True) -> tuple[list[dict], list[str]]:
    """Devuelve (operaciones, avisos). Cada operacion lleva 'clave' y 'tipo'."""
    mapa = data.get("campos") or CAMPOS_POR_DEFECTO
    pares, sobrantes, avisos = emparejar(data["tareas"], tablero["items"])
    ops: list[dict] = []
    for t, it in pares:
        titulo = t["title"].strip()
        cuerpo = norm_texto(t["body"]) if "body" in t else None  # sin "body" = no tocar
        base = {"clave": t["clave"]}
        if it is None:
            if t.get("issue"):
                rec = resolver(t["issue"])
                ops.append({**base, "tipo": "agregar_issue", "url": t["issue"], "content_id": rec["id"],
                            "content_tipo": rec["__typename"]})
                actual = norm_texto(rec["body"])
                if sync_issues and (rec["title"].strip() != titulo or (cuerpo is not None and actual != cuerpo)):
                    ops.append({**base, "tipo": "editar_issue", "content_id": rec["id"],
                                "content_tipo": rec["__typename"], "title": titulo,
                                "body": actual if cuerpo is None else cuerpo})
            else:
                ops.append({**base, "tipo": "crear_draft", "title": titulo, "body": cuerpo or ""})
        else:
            actual = norm_texto(it["body"])
            nuevo_cuerpo = actual if cuerpo is None else cuerpo
            cambia = it["title"].strip() != titulo or actual != nuevo_cuerpo
            if cambia and not it["content_id"]:
                avisos.append(f"{t['clave']}: sin acceso al contenido del item (repo privado sin permiso?); omitido")
                cambia = False
            if cambia and it["tipo"] == "DraftIssue":
                ops.append({**base, "tipo": "editar_draft", "item": it["item"], "draft_id": it["content_id"],
                            "title": titulo, "body": nuevo_cuerpo})
            elif cambia and sync_issues:
                ops.append({**base, "tipo": "editar_issue", "item": it["item"], "content_id": it["content_id"],
                            "content_tipo": it["tipo"], "title": titulo, "body": nuevo_cuerpo})
            elif cambia:
                avisos.append(f"{t['clave']}: titulo/cuerpo del issue difiere (omitido por --sin-issues)")
        for op in cambios_de_campos(t, it, tablero, mapa):
            ops.append({**base, **op, "item": it["item"] if it else None})
    for s in sobrantes:
        avisos.append(f"en el tablero pero no en tareas.json (no se borra): {s['title']} [{s['item']}]")
    return ops, avisos


# ---------------------------------------------------------------- aplicar

def aplicar(ops: list[dict], gql: GQL, project_id: str) -> dict[str, str]:
    """Ejecuta en orden. Devuelve {clave: item_id} de los items creados/agregados."""
    nuevos: dict[str, str] = {}
    for op in ops:
        tipo = op["tipo"]
        if tipo == "crear_draft":
            d = gql(M_CREAR_DRAFT, {"p": project_id, "t": op["title"], "b": op["body"]})
            nuevos[op["clave"]] = d["addProjectV2DraftIssue"]["projectItem"]["id"]
            print(f"creado {op['clave']}: {nuevos[op['clave']]}", flush=True)
        elif tipo == "agregar_issue":
            d = gql(M_AGREGAR, {"p": project_id, "c": op["content_id"]})
            nuevos[op["clave"]] = d["addProjectV2ItemById"]["item"]["id"]
            print(f"agregado {op['clave']}: {nuevos[op['clave']]}", flush=True)
        elif tipo == "editar_draft":
            gql(M_EDITAR_DRAFT, {"d": op["draft_id"], "t": op["title"], "b": op["body"]})
        elif tipo == "editar_issue":
            m = M_EDITAR_PR if op["content_tipo"] == "PullRequest" else M_EDITAR_ISSUE
            gql(m, {"i": op["content_id"], "t": op["title"], "b": op["body"]})
        elif tipo == "campo":
            item = op["item"] or nuevos.get(op["clave"])
            if not item:
                raise RuntimeError(f"{op['clave']}: no hay item para fijar {op['campo']}")
            gql(M_CAMPO, {"p": project_id, "i": item, "f": op["field_id"], "o": op["option_id"]})
        else:
            raise ValueError(f"operacion desconocida: {tipo}")
    return nuevos


# ---------------------------------------------------------------- exportar

def exportar(tablero: dict, owner: str, numero: int, mapa: dict | None = None) -> dict:
    mapa = mapa or CAMPOS_POR_DEFECTO
    tareas, claves = [], set()
    for it in tablero["items"]:
        if it["archivado"]:
            continue
        base = slug(it["title"])
        clave, n = base, 2
        while clave in claves:
            clave, n = f"{base}-{n}", n + 1
        claves.add(clave)
        t = {"clave": clave, "title": it["title"], "carta": carta_de_titulo(it["title"])}
        for clave_json, campo in mapa.items():
            t[clave_json] = it["valores"].get(campo)
        t["issue"] = it["url"]
        t["item"] = it["item"]
        t["body"] = norm_texto(it["body"])
        tareas.append(t)
    return {
        "proyecto": {"owner": owner, "numero": numero, "id": tablero["project_id"]},
        "campos": mapa,
        "opciones": {campo: list(tablero["campos"].get(campo, {}).get("opciones", {}))
                     for campo in mapa.values()},
        "tareas": tareas,
    }


# ---------------------------------------------------------------- informe

def describir(op: dict) -> str:
    t = op["tipo"]
    if t == "campo":
        return f"{op['clave']}: {op['campo']} {op['de'] or '(vacio)'} -> {op['a']}"
    if t == "crear_draft":
        return f"{op['clave']}: CREAR draft «{op['title']}»"
    if t == "agregar_issue":
        return f"{op['clave']}: AGREGAR {op['url']}"
    if t == "editar_draft":
        return f"{op['clave']}: editar titulo/cuerpo del draft ({op['draft_id']})"
    if t == "editar_issue":
        return f"{op['clave']}: editar titulo/cuerpo del {op['content_tipo']}"
    return f"{op['clave']}: {t}"


def informe(ops: list[dict], avisos: list[str], modo: str) -> str:
    lineas = [f"## Sync tablero Arcanos — {modo}", "", f"**{len(ops)} cambio(s)**", ""]
    lineas += [f"- {describir(o)}" for o in ops] or ["- (nada que cambiar)"]
    if avisos:
        lineas += ["", f"**Avisos ({len(avisos)})**", ""] + [f"- {a}" for a in avisos]
    return "\n".join(lineas) + "\n"


def publicar_resumen(texto: str) -> None:
    print(texto)
    ruta = os.environ.get("GITHUB_STEP_SUMMARY")
    if ruta:
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(texto)


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None, gql: GQL | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("modo", choices=["exportar", "plan", "aplicar"])
    ap.add_argument("--tareas", default="tareas.json")
    ap.add_argument("--salida", default="tareas.json", help="destino de 'exportar'")
    ap.add_argument("--owner", default=None)
    ap.add_argument("--numero", type=int, default=None)
    ap.add_argument("--sin-issues", action="store_true",
                    help="no tocar titulo/cuerpo de issues reales (solo drafts y campos)")
    a = ap.parse_args(argv)

    data = None
    if a.modo != "exportar":
        with open(a.tareas, encoding="utf-8") as f:
            data = json.load(f)
    proy = (data or {}).get("proyecto", {})
    owner = a.owner or proy.get("owner") or "el-ermitanho"
    numero = a.numero or proy.get("numero") or 1

    if gql is None:
        token = os.environ.get("GH_TOKEN")
        if not token:
            print("Falta GH_TOKEN (secreto PROJECT_TOKEN).", file=sys.stderr)
            return 2
        gql = gql_http(token)

    tablero = leer_tablero(gql, owner, numero)
    if proy.get("id") and proy["id"] != tablero["project_id"]:
        print(f"tareas.json apunta a {proy['id']} pero el tablero es {tablero['project_id']}", file=sys.stderr)
        return 1

    if a.modo == "exportar":
        salida = exportar(tablero, owner, numero)
        with open(a.salida, "w", encoding="utf-8", newline="\n") as f:
            json.dump(salida, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"Exportadas {len(salida['tareas'])} tareas a {a.salida}")
        return 0

    errores = validar(data, tablero["campos"])
    if errores:
        publicar_resumen("## tareas.json no es valido\n\n" + "\n".join(f"- {e}" for e in errores) + "\n")
        return 1

    def resolver(url: str) -> dict:
        rec = gql(Q_RECURSO, {"url": url}).get("resource")
        if not rec or rec.get("__typename") not in ("Issue", "PullRequest"):
            raise RuntimeError(f"No encuentro el issue/PR {url} (token sin acceso al repo?)")
        return rec

    ops, avisos = planear(data, tablero, resolver, sync_issues=not a.sin_issues)
    publicar_resumen(informe(ops, avisos, a.modo))
    if a.modo == "aplicar" and ops:
        nuevos = aplicar(ops, gql, tablero["project_id"])
        if nuevos:
            publicar_resumen("Items nuevos (copia el id a 'item' en tareas.json, o corre 'exportar'):\n\n"
                             + "\n".join(f"- {c}: `{i}`" for c, i in nuevos.items()) + "\n")
        print(f"Aplicados {len(ops)} cambio(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
