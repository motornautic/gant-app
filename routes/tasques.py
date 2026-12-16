from flask import Blueprint, render_template, request, redirect, url_for, current_app, jsonify, session, abort
import pandas as pd
import os, re
import json
from werkzeug.utils import secure_filename
from db import carregar_tasques, guardar_tasques, carregar_operaris
from routes.embarcacions import carregar_embarcacions, guardar_video_embarcacio, estampar_data_fotografia
from routes.operari import extreure_historial_hores, extreure_historial_material, calcular_total_formatted, extreure_historial_material_no_subministrat
from datetime import datetime, timedelta
from uuid import uuid4
from decimal import Decimal, InvalidOperation

tasques_bp = Blueprint('tasques', __name__)


def obtenir_operaris_crono_actiu(valor):
    """Retorna noms d'operaris amb cronòmetres iniciats per una tasca."""
    crono_text = str(valor or "").strip()
    if not crono_text or crono_text.lower() in ("nan", "none", "{}"):
        return []
    if crono_text.startswith("{"):
        try:
            dades = json.loads(crono_text)
            if isinstance(dades, dict):
                return [str(nom) for nom, inici in dades.items() if str(inici or "").strip()]
        except (ValueError, TypeError):
            return []
        return []
    # Registres antics amb un únic inici de crono.
    return ["General"]



def _llegir_estimacio(valor):
    """Admet 2,5 o 2.5 hores. Valor buit = sense estimació."""
    raw = str(valor or "").strip().replace(",", ".")
    if not raw or raw.lower() in ("nan", "none"):
        return None
    try:
        n = Decimal(raw)
        if not n.is_finite() or not (Decimal('0') < n <= Decimal('100000')):
            return None
        return n
    except InvalidOperation:
        return None


def _validar_estimacio_formulari(valor):
    raw = str(valor or "").strip()
    if not raw:
        return ""
    n = _llegir_estimacio(raw)
    if n is None:
        return None
    return format(n, 'f')


def _hores_reals_minuts(historial):
    """Suma durades de registres de treball ja tancats (sense hores del crono actiu)."""
    total = 0
    for h in historial:
        durada = str(h.get('total', ''))
        match = re.search(r'(\d+)h\s*(\d+)m', durada)
        if match:
            total += int(match.group(1)) * 60 + int(match.group(2))
        else:
            # Compatibilitat amb registres antics; es descarta durada malformada.
            continue
    return total


def _resum_estimacio(row, historial):
    estimacio = _llegir_estimacio(row.get('Hores_Estimades', ''))
    reals = _hores_reals_minuts(historial)
    if estimacio is None:
        return {'te_estimacio': False, 'hores_reals': reals // 60,
                'minuts_reals': reals % 60, 'percentatge': 0,
                'ample_barra': 0, 'desviacio_text': '', 'estat_estimacio': 'sense'}
    estimats = float(estimacio)
    percentatge = (reals / 60) / estimats * 100
    delta = reals - round(estimats * 60)
    minuts_abs = abs(delta)
    desviacio = f'{minuts_abs // 60}h {minuts_abs % 60:02d}m'
    return {
        'te_estimacio': True, 'hores_estimades_visual': str(estimacio).replace('.', ','),
        'hores_reals': reals // 60, 'minuts_reals': reals % 60,
        'percentatge': round(percentatge), 'ample_barra': min(100, max(0, percentatge)),
        'desviacio_text': desviacio,
        'estat_estimacio': 'superat' if percentatge > 100 else 'limit' if percentatge >= 90 else 'be',
    }

@tasques_bp.route("/tasques/cronometres-actius", methods=["GET"])
def cronometres_actius():
    # Protegit pel control d'administració que ja existeix a app.py.
    df = carregar_tasques()
    actius = {}
    if not df.empty:
        for idx, row in df.iterrows():
            noms = obtenir_operaris_crono_actiu(row.get("Inici_Crono", ""))
            if noms:
                actius[str(idx)] = noms
    resposta = jsonify({"ok": True, "actius": actius})
    resposta.headers["Cache-Control"] = "no-store"
    return resposta

def _data_iso(valor):
    """Accepta AAAA-MM-DD o DD/MM/AAAA i retorna una date (o None)."""
    text = str(valor or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try: return datetime.strptime(text, fmt).date()
        except ValueError: pass
    return None

def _ocupacio_operaris(tasques):
    """Dies amb tasques assignades per operari (per acolorir-los al calendari).
    Compta les tasques vives: no les finalitzades, arxivades ni pressupostos."""
    ocupacio = {}
    for t in tasques:
        if str(t.get("Estat", "")).strip() in ("Finalitzada", "Arxivada", "Pressupost"):
            continue
        inici = _data_iso(t.get("Data_Inici"))
        if not inici:
            continue
        fi = _data_iso(t.get("Data_Fi")) or inici
        if fi < inici:
            fi = inici
        if (fi - inici).days > 366:           # protecció davant d'una data errònia
            fi = inici + timedelta(days=366)
        registre = {"i": inici.isoformat(), "f": fi.isoformat(), "x": t.get("csv_index"),
                    "t": str(t.get("Titol_Tasca", "") or "")[:60], "e": str(t.get("Embarcació", "") or "")[:40]}
        for op in str(t.get("Operari", "") or "").split(","):
            op = op.strip()
            if op:
                ocupacio.setdefault(op, []).append(registre)
    return ocupacio

@tasques_bp.route("/tasques", methods=["GET"])
def vista_tasques():
    df_tasques = carregar_tasques()
    df_emb = carregar_embarcacions()
    operaris = carregar_operaris()
    
    tasques_llista = []
    task_view_idx = request.args.get("view_idx", type=int)
    task_edit_idx = request.args.get("edit_idx", type=int)
    
    tasca_view = None
    tasca_edit = None
    
    if not df_tasques.empty:
        if "Data_Creacio" not in df_tasques.columns:
            df_tasques["Data_Creacio"] = ""
        if "Project_Manager" not in df_tasques.columns:
            df_tasques["Project_Manager"] = ""

        for idx, row in df_tasques.iterrows():
            item = row.to_dict()
            item["csv_index"] = idx
            item["hores_formatted"] = calcular_total_formatted(item.get("Comentaris_Operari", ""))
            item["historial_hores"] = extreure_historial_hores(item.get("Comentaris_Operari", ""))
            item.update(_resum_estimacio(item, item["historial_hores"]))
            item["historial_material"] = extreure_historial_material(item.get("Material_Demanat", ""))
            item["historial_mat_no_subministrat"] = extreure_historial_material_no_subministrat(item.get("Material_No_Subministrat", ""))

            # Presència de cronòmetre actiu, independent de l'estat "En Curs".
            item["operaris_cronos_actius"] = obtenir_operaris_crono_actiu(row.get("Inici_Crono", ""))

            emb_folder = secure_filename(item.get("Embarcació", "GENERAL"))
            folder_path = os.path.join(current_app.config['UPLOAD_FOLDER'], emb_folder)
            fotos = []
            if os.path.exists(folder_path):
                fotos = [f"/uploads/{emb_folder}/{f}" for f in os.listdir(folder_path) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp'))]
            item["fotos"] = fotos
            item["videos"] = ([f"/uploads/{emb_folder}/{f}" for f in sorted(os.listdir(folder_path))
                               if f.lower().endswith(('.mp4', '.mov', '.webm'))]
                              if os.path.isdir(folder_path) else [])
            
            tasques_llista.append(item)
            
            if task_view_idx is not None and task_view_idx == idx:
                tasca_view = item
                
            if task_edit_idx is not None and task_edit_idx == idx:
                tasca_edit = item

    embarcacions_llista = sorted(df_emb["Nom"].dropna().unique().tolist()) if not df_emb.empty and "Nom" in df_emb.columns else []

    return render_template(
        "tasques.html", 
        tasques=tasques_llista, 
        embarcacions=embarcacions_llista, 
        operaris=operaris,
        ocupacio=_ocupacio_operaris(tasques_llista),
        tasca_view=tasca_view,
        tasca_edit=tasca_edit
    )

@tasques_bp.route("/afegir_tasca", methods=["POST"])
def afegir_tasca():
    operaris_llista = request.form.getlist("operaris")
    operaris_str = ", ".join(operaris_llista) if operaris_llista else request.form.get("operari", "").strip()
    
    embarcacio = request.form.get("embarcacio", "").strip()
    titol = request.form.get("titol", "").strip()
    project_manager = request.form.get("project_manager", "").strip()
    detall = request.form.get("detall", "").strip()
    prioritat = request.form.get("prioritat", "Normal")
    estat_inicial = request.form.get("estat_inicial", "Pendent").strip()
    estimacio = _validar_estimacio_formulari(request.form.get('hores_estimades'))
    if estimacio is None:
        return 'Hores estimades invàlides: indica un nombre positiu (per exemple 2,5).', 400
    
    avui_str = datetime.now().strftime("%Y-%m-%d")
    data_inici = request.form.get("data_inici", "").strip()
    data_fi = request.form.get("data_fi", "").strip()
    
    if titol and embarcacio:
        df = carregar_tasques()
        
        if "Data_Inici" not in df.columns: df["Data_Inici"] = ""
        if "Data_Fi" not in df.columns: df["Data_Fi"] = ""
        if "Data_Creacio" not in df.columns: df["Data_Creacio"] = ""
        if "Project_Manager" not in df.columns: df["Project_Manager"] = ""
        
        nova_tasca = pd.DataFrame([{
            "Embarcació": embarcacio,
            "Titol_Tasca": titol,
            "Project_Manager": project_manager,
            "Tasques_Detall": detall,
            "Operari": operaris_str,
            "Prioritat": prioritat,
            "Estat": estat_inicial,
            "Data_Creacio": avui_str,
            "Data_Inici": data_inici,
            "Data_Fi": data_fi,
            "Inici_Crono": "",
            "Hores_Imputades": "0",
            "Hores_Estimades": estimacio,
            "Comentaris_Operari": "",
            "Notes_Text": "",
            "Material_Demanat": "",
            "Material_No_Subministrat": ""
        }])
        df = pd.concat([df, nova_tasca], ignore_index=True)
        guardar_tasques(df)
        
    return redirect(url_for("tasques.vista_tasques"))

@tasques_bp.route("/editar_tasca", methods=["POST"])
def editar_tasca():
    idx = int(request.form.get("csv_index"))
    estimacio = _validar_estimacio_formulari(request.form.get('hores_estimades'))
    if estimacio is None:
        return 'Hores estimades invàlides: indica un nombre positiu (per exemple 2,5).', 400
    df = carregar_tasques()

    if 0 <= idx < len(df):
        if 'Hores_Estimades' not in df.columns:
            df['Hores_Estimades'] = ''
        df.at[df.index[idx], 'Hores_Estimades'] = estimacio
        operaris_llista = request.form.getlist("operaris")
        operaris_str = ", ".join(operaris_llista) if operaris_llista else request.form.get("operari", "").strip()
        
        df.at[idx, "Embarcació"] = request.form.get("embarcacio", "").strip()
        df.at[idx, "Titol_Tasca"] = request.form.get("titol", "").strip()
        df.at[idx, "Project_Manager"] = request.form.get("project_manager", "").strip()
        df.at[idx, "Tasques_Detall"] = request.form.get("detall", "").strip()
        df.at[idx, "Operari"] = operaris_str
        df.at[idx, "Prioritat"] = request.form.get("prioritat", "Normal")
        
        if "Data_Inici" not in df.columns: df["Data_Inici"] = ""
        if "Data_Fi" not in df.columns: df["Data_Fi"] = ""
        if "Project_Manager" not in df.columns: df["Project_Manager"] = ""
        
        df.at[idx, "Data_Inici"] = request.form.get("data_inici", "").strip()
        df.at[idx, "Data_Fi"] = request.form.get("data_fi", "").strip()
        
        guardar_tasques(df)
        
    return redirect(url_for("tasques.vista_tasques"))

@tasques_bp.route("/canviar_estat_tasca", methods=["POST"])
def canviar_estat_tasca():
    idx = int(request.form.get("csv_index"))
    nou_estat = request.form.get("nou_estat")
    
    df = carregar_tasques()
    if 0 <= idx < len(df):
        df.at[idx, "Estat"] = nou_estat
        guardar_tasques(df)
        
    return redirect(url_for("tasques.vista_tasques"))

@tasques_bp.route("/aprovar_pressupost", methods=["POST"])
def aprovar_pressupost():
    idx = int(request.form.get("csv_index"))
    df = carregar_tasques()
    if 0 <= idx < len(df):
        df.at[idx, "Estat"] = "Pendent"
        guardar_tasques(df)
    return redirect(url_for("tasques.vista_tasques"))

@tasques_bp.route("/eliminar_tasca", methods=["POST"])
def eliminar_tasca():
    idx = int(request.form.get("csv_index"))
    df = carregar_tasques()
    if 0 <= idx < len(df):
        df = df.drop(idx).reset_index(drop=True)
        guardar_tasques(df)
    return redirect(url_for("tasques.vista_tasques"))

@tasques_bp.route("/arxiu", methods=["GET"])
def vista_arxiu():
    df_tasques = carregar_tasques()
    tasques_arxivades = []
    
    if not df_tasques.empty:
        for idx, row in df_tasques.iterrows():
            item = row.to_dict()
            item["csv_index"] = idx
            
            if str(item.get("Estat", "")).strip() == "Arxivada":
                item["hores_formatted"] = calcular_total_formatted(item.get("Comentaris_Operari", ""))
                tasques_arxivades.append(item)

    return render_template("arxiu.html", tasques=tasques_arxivades)

@tasques_bp.route("/arxivar_tasca", methods=["POST"])
def arxivar_tasca():
    idx = int(request.form.get("csv_index"))
    accio = request.form.get("accio", "arxivar")
    redirect_to = request.form.get("redirect_to", "tasques")
    
    df = carregar_tasques()
    if 0 <= idx < len(df):
        if accio == "arxivar":
            df.at[idx, "Estat"] = "Arxivada"
        else:
            df.at[idx, "Estat"] = "Finalitzada"
            
        guardar_tasques(df)
        
    if redirect_to == "arxiu":
        return redirect(url_for("tasques.vista_arxiu"))
    elif redirect_to == "operari":
        operari_sel = request.form.get("operari_sel", "")
        return redirect(url_for("operari.vista_operari", operari=operari_sel))
    return redirect(url_for("tasques.vista_tasques"))

@tasques_bp.route("/toggle_pressupost_enviat", methods=["POST"])
def toggle_pressupost_enviat():
    idx = int(request.form.get("csv_index"))
    df = carregar_tasques()
    
    if 0 <= idx < len(df):
        if "Pressupost_Enviat" not in df.columns:
            df["Pressupost_Enviat"] = "0"
            
        estat_actual = str(df.at[idx, "Pressupost_Enviat"]).strip()
        df.at[idx, "Pressupost_Enviat"] = "0" if estat_actual == "1" else "1"
        guardar_tasques(df)
        
    return redirect(url_for("tasques.vista_tasques"))






# Pujar fotos o vídeos des de la vista d'administració d'una tasca.
@tasques_bp.route("/tasques/pujar-media", methods=["POST"])
def pujar_media_tasca():
    if not session.get("admin_autenticat"):
        abort(403)
    try:
        idx = int(request.form.get("csv_index", ""))
    except (TypeError, ValueError):
        abort(400)
    df = carregar_tasques()
    if not 0 <= idx < len(df):
        abort(404)
    embarcacio = str(df.iloc[idx].get("Embarcació", "")).strip()
    df_emb = carregar_embarcacions()
    if (not embarcacio or df_emb.empty or "Nom" not in df_emb.columns or
        not df_emb["Nom"].astype(str).str.strip().str.casefold().eq(embarcacio.casefold()).any()):
        abort(400, "L'embarcació de la tasca no existeix a la base de dades.")
    video = request.files.get("video")
    if video and video.filename:
        guardar_video_embarcacio(video, embarcacio)
    else:
        foto = request.files.get("foto")
        if not foto or not foto.filename:
            abort(400, "Selecciona una fotografia o un vídeo.")
        mida_max = 12 * 1024 * 1024
        dades = foto.stream.read(mida_max + 1)
        if not dades or len(dades) > mida_max: abort(413, "La fotografia supera els 12 MB.")
        ext = os.path.splitext(secure_filename(foto.filename))[1].lower()
        signatures = {
            '.jpg': dades.startswith(bytes.fromhex('FFD8FF')),
            '.jpeg': dades.startswith(bytes.fromhex('FFD8FF')),
            '.png': dades.startswith(bytes.fromhex('89504E470D0A1A0A')),
            '.webp': dades.startswith(b'RIFF') and dades[8:12] == b'WEBP',
        }
        if not signatures.get(ext, False): abort(400, "Només JPG, PNG o WEBP.")
        from werkzeug.utils import secure_filename as nom_segur
        carpeta = nom_segur(embarcacio)
        desti = os.path.join(current_app.config['UPLOAD_FOLDER'], carpeta)
        os.makedirs(desti, exist_ok=True)
        moment = datetime.now()
        dades_finals = estampar_data_fotografia(dades, ext, moment.strftime('%d/%m/%Y %H:%M'))
        filename = f"{moment:%Y%m%d_%H%M%S}_{uuid4().hex[:12]}{ext}"
        with open(os.path.join(desti, filename), 'wb') as handle:
            handle.write(dades_finals)
    return redirect(url_for('tasques.vista_tasques', view_idx=idx) + '#media-tasca')







