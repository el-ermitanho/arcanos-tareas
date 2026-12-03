"""Pruebas sin red: un tablero falso en memoria que entiende las queries/mutations del script.

Correr:  python -m unittest herramientas/test_sync_project.py
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(__file__))
import sync_project as sp  # noqa: E402


class TableroFalso:
    def __init__(self, n_items=0):
        self.pid = "PVT_kwHOA2CL3s4BtqPZ"
        self.campos = {
            "Status": {"id": "F_st", "opciones": {"Todo": "o1", "In Progress": "o2", "Done": "o3"}},
            "Prioridad": {"id": "F_pr", "opciones": {"Alta": "p1", "Media": "p2", "Baja": "p3"}},
            "Plataforma": {"id": "F_pl", "opciones": {"Android": "a1", "Windows": "a2", "Web": "a3"}},
        }
        self.items = []          # dicts: id, archivado, content(dict), valores{campo:nombre}
        self.issues = {}         # url -> content
        self.mutaciones = []
        self.seq = 0
        for i in range(n_items):
            self.nuevo_draft(f"Tarea {i}", f"cuerpo {i}")

    def _id(self, pre):
        self.seq += 1
        return f"{pre}_{self.seq}"

    def nuevo_draft(self, titulo, cuerpo):
        it = {"id": self._id("PVTI"), "archivado": False, "valores": {},
              "content": {"__typename": "DraftIssue", "id": self._id("DI"), "title": titulo, "body": cuerpo}}
        self.items.append(it)
        return it

    def nuevo_issue(self, url, titulo, cuerpo, en_tablero=True):
        c = {"__typename": "Issue", "id": self._id("I"), "title": titulo, "body": cuerpo, "url": url}
        self.issues[url] = c
        if en_tablero:
            it = {"id": self._id("PVTI"), "archivado": False, "valores": {}, "content": c}
            self.items.append(it)
            return it
        return c

    def _nodo(self, it):
        fv = [{"name": v, "field": {"name": k}} for k, v in it["valores"].items()]
        fv.append({})  # valores de otros tipos llegan como objetos vacios
        return {"id": it["id"], "isArchived": it["archivado"], "fieldValues": {"nodes": fv},
                "content": it["content"]}

    def __call__(self, q, v):
        if "fields(first:50)" in q:
            return {"user": {"projectV2": {"id": self.pid, "fields": {"nodes": [
                {"id": "F_title", "name": "Title"},
                *[{"id": c["id"], "name": n, "options": [{"id": i, "name": o} for o, i in c["opciones"].items()]}
                  for n, c in self.campos.items()]]}}}}
        if "items(first:100" in q:
            ini = int(v["after"] or 0)
            pag = self.items[ini:ini + 100]
            fin = ini + len(pag)
            return {"user": {"projectV2": {"items": {
                "pageInfo": {"hasNextPage": fin < len(self.items), "endCursor": str(fin)},
                "nodes": [self._nodo(i) for i in pag]}}}}
        if "resource(url" in q:
            return {"resource": self.issues.get(v["url"])}
        self.mutaciones.append(q)
        if "addProjectV2DraftIssue" in q:
            it = self.nuevo_draft(v["t"], v["b"])
            return {"addProjectV2DraftIssue": {"projectItem": {"id": it["id"], "content": {"id": it["content"]["id"]}}}}
        if "addProjectV2ItemById" in q:
            c = next(c for c in self.issues.values() if c["id"] == v["c"])
            it = {"id": self._id("PVTI"), "archivado": False, "valores": {}, "content": c}
            self.items.append(it)
            return {"addProjectV2ItemById": {"item": {"id": it["id"]}}}
        if "updateProjectV2DraftIssue" in q:
            c = next(i["content"] for i in self.items if i["content"]["id"] == v["d"])
            assert v["d"].startswith("DI_"), "el draft se edita con DI_, no con PVTI_"
            c.update(title=v["t"], body=v["b"])
            return {}
        if "updateIssue" in q:
            c = next(c for c in self.issues.values() if c["id"] == v["i"])
            c.update(title=v["t"], body=v["b"])
            return {}
        if "updateProjectV2ItemFieldValue" in q:
            it = next(i for i in self.items if i["id"] == v["i"])
            campo = next(n for n, c in self.campos.items() if c["id"] == v["f"])
            nombre = next(o for o, i in self.campos[campo]["opciones"].items() if i == v["o"])
            it["valores"][campo] = nombre
            return {}
        raise AssertionError("query desconocida: " + q[:80])


def correr(tablero, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = sp.main(list(args), gql=tablero)
    return rc, buf.getvalue()


class Pruebas(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ruta = os.path.join(self.dir, "tareas.json")

    def escribir(self, tareas, **extra):
        data = {"proyecto": {"owner": "el-ermitanho", "numero": 1, "id": "PVT_kwHOA2CL3s4BtqPZ"}, "tareas": tareas}
        data.update(extra)
        with open(self.ruta, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_pagina_mas_de_100_items(self):
        tb = TableroFalso(n_items=130)
        tab = sp.leer_tablero(tb, "el-ermitanho", 1)
        self.assertEqual(len(tab["items"]), 130)

    def test_exportar_y_luego_aplicar_es_idempotente(self):
        tb = TableroFalso()
        a = tb.nuevo_draft("0 · El Mazo — OTA: pipeline", "Qué es: OTA.\r\nSiguiente: secretos.")
        a["valores"] = {"Status": "In Progress", "Prioridad": "Alta", "Plataforma": "Android"}
        b = tb.nuevo_issue("https://github.com/el-ermitanho/el-mago/issues/1", "I · El Mago — x", "cuerpo")
        b["valores"] = {"Status": "Todo"}
        rc, _ = correr(tb, "exportar", "--salida", self.ruta)
        self.assertEqual(rc, 0)
        with open(self.ruta, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(len(data["tareas"]), 2)
        self.assertEqual(data["tareas"][0]["carta"], "0 · El Mazo")
        self.assertEqual(data["tareas"][0]["clave"], "0-el-mazo-ota-pipeline")
        n = len(tb.mutaciones)
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(rc, 0)
        self.assertEqual(len(tb.mutaciones), n, out)
        self.assertIn("0 cambio(s)", out)

    def test_upsert_crea_edita_y_fija_campos(self):
        tb = TableroFalso()
        d = tb.nuevo_draft("Argos — revisar", "viejo")
        tb.nuevo_issue("https://github.com/el-ermitanho/el-sol/issues/1", "XIX · El Sol — a", "b", en_tablero=False)
        self.escribir([
            {"clave": "argos", "title": "Argos — revisar", "body": "nuevo", "status": "Done", "prioridad": "Media"},
            {"clave": "nuevo", "title": "V330 — Ollama", "body": "IA local", "status": "Todo", "plataforma": "Windows"},
            {"clave": "sol", "title": "XIX · El Sol — a", "body": "b",
             "issue": "https://github.com/el-ermitanho/el-sol/issues/1", "status": "In Progress"},
        ])
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(rc, 0, out)
        self.assertEqual(d["content"]["body"], "nuevo")
        self.assertEqual(d["valores"], {"Status": "Done", "Prioridad": "Media"})
        nuevo = next(i for i in tb.items if i["content"]["title"] == "V330 — Ollama")
        self.assertEqual(nuevo["valores"], {"Status": "Todo", "Plataforma": "Windows"})
        sol = next(i for i in tb.items if i["content"].get("url", "").endswith("el-sol/issues/1"))
        self.assertEqual(sol["valores"], {"Status": "In Progress"})
        # segunda corrida: nada (el draft nuevo se empareja por titulo)
        n = len(tb.mutaciones)
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(len(tb.mutaciones), n, out)

    def test_cuerpo_de_issue_real_se_actualiza_y_sin_issues_lo_respeta(self):
        tb = TableroFalso()
        it = tb.nuevo_issue("https://github.com/el-ermitanho/justicia/issues/1", "XI · Justicia", "viejo")
        self.escribir([{"clave": "j", "title": "XI · Justicia", "body": "nuevo",
                        "issue": "https://github.com/el-ermitanho/justicia/issues/1"}])
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta, "--sin-issues")
        self.assertEqual(it["content"]["body"], "viejo")
        self.assertIn("omitido", out)
        correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(it["content"]["body"], "nuevo")

    def test_opcion_inexistente_falla_sin_escribir(self):
        tb = TableroFalso()
        tb.nuevo_draft("x", "")
        self.escribir([{"clave": "x", "title": "x", "plataforma": "iOS"}])
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(rc, 1)
        self.assertIn("recrea el campo", out)
        self.assertEqual(tb.mutaciones, [])

    def test_nunca_borra_sobrantes(self):
        tb = TableroFalso(n_items=3)
        self.escribir([])
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(rc, 0)
        self.assertEqual(len(tb.items), 3)
        self.assertEqual(out.count("no se borra"), 3)

    def test_plan_no_escribe(self):
        tb = TableroFalso()
        self.escribir([{"clave": "n", "title": "nueva", "status": "Todo"}])
        rc, out = correr(tb, "plan", "--tareas", self.ruta)
        self.assertEqual(tb.mutaciones, [])
        self.assertIn("CREAR draft", out)

    def test_validacion_claves_repetidas_e_item_mal(self):
        tb = TableroFalso()
        self.escribir([{"clave": "a", "title": "t"}, {"clave": "a", "title": "u", "item": "DI_x"}])
        rc, out = correr(tb, "plan", "--tareas", self.ruta)
        self.assertEqual(rc, 1)
        self.assertIn("repetido", out)
        self.assertIn("PVTI_", out)

    def test_sin_body_no_borra_la_descripcion(self):
        tb = TableroFalso()
        d = tb.nuevo_draft("Argos", "descripcion real")
        it = tb.nuevo_issue("https://github.com/el-ermitanho/el-sol/issues/1", "Sol viejo", "cuerpo real")
        self.escribir([{"clave": "a", "title": "Argos", "status": "Todo"},
                       {"clave": "s", "title": "Sol nuevo", "issue": "https://github.com/el-ermitanho/el-sol/issues/1"}])
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(rc, 0, out)
        self.assertEqual(d["content"]["body"], "descripcion real")
        self.assertEqual(it["content"]["title"], "Sol nuevo")
        self.assertEqual(it["content"]["body"], "cuerpo real")

    def test_draft_archivado_no_le_gana_al_activo(self):
        tb = TableroFalso()
        viejo = tb.nuevo_draft("Repetida", "")
        viejo["archivado"] = True
        activo = tb.nuevo_draft("Repetida", "")
        self.escribir([{"clave": "r", "title": "Repetida", "status": "Done"}])
        correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(activo["valores"], {"Status": "Done"})
        self.assertEqual(viejo["valores"], {})

    def test_item_sin_acceso_se_omite(self):
        tb = TableroFalso()
        it = tb.nuevo_issue("https://github.com/el-ermitanho/el-mundo/issues/1", "Mundo", "x")
        it["content"] = {}  # repo privado sin permiso: GitHub devuelve content vacio
        tb.issues["https://github.com/el-ermitanho/el-mundo/issues/1"] = None
        self.escribir([{"clave": "m", "title": "Mundo cambiado", "item": it["id"],
                        "issue": "https://github.com/el-ermitanho/el-mundo/issues/1"}])
        rc, out = correr(tb, "aplicar", "--tareas", self.ruta)
        self.assertEqual(rc, 0, out)
        self.assertIn("sin acceso", out)
        self.assertEqual(tb.mutaciones, [])

    def test_texto_normaliza_crlf(self):
        self.assertEqual(sp.norm_texto("a\r\nb\n\n"), "a\nb")
        self.assertIsNone(sp.carta_de_titulo("sin separador"))


if __name__ == "__main__":
    unittest.main()
