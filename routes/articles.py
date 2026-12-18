from flask import Blueprint, render_template, request, redirect, url_for, send_file
import pandas as pd
import io
from db import carregar_articles, guardar_articles

articles_bp = Blueprint('articles', __name__)

ARTICLES_PER_PAGINA = 50

@articles_bp.route("/articles", methods=["GET"])
def vista_articles():
    df = carregar_articles()

    # Assegurar que les noves columnes existeixin
    for col in ["Stock", "Ubicacio"]:
        if col not in df.columns:
            df[col] = ""

    cerca = request.args.get("cerca", "").strip().lower()
    pagina = request.args.get("pagina", 1, type=int) or 1
    total_catalog = len(df)

    # Cerca vectoritzada (tot d'un cop, sense recórrer fila a fila): cada paraula
    # ha de sortir a la referència, la ref. interna, la descripció o la ubicació.
    if cerca and not df.empty:
        text = (df["Ref"].astype(str) + " " + df["Ref_Interna"].astype(str) + " "
                + df["Descripcio"].astype(str) + " " + df["Ubicacio"].astype(str)).str.lower()
        coincideix = pd.Series(True, index=df.index)
        for paraula in cerca.split():
            coincideix &= text.str.contains(paraula, regex=False)
        df = df[coincideix]

    # Paginació: només es construeixen i s'envien les files de la pàgina actual.
    total = len(df)
    pagines = max(1, -(-total // ARTICLES_PER_PAGINA))
    pagina = min(max(pagina, 1), pagines)
    inici = (pagina - 1) * ARTICLES_PER_PAGINA
    tros = df.iloc[inici:inici + ARTICLES_PER_PAGINA]

    articles = []
    for idx, ref, ref_int, desc, stock, ubicacio in zip(
            tros.index, tros["Ref"], tros["Ref_Interna"], tros["Descripcio"], tros["Stock"], tros["Ubicacio"]):
        stock = str(stock).strip()
        ubicacio = str(ubicacio).strip()
        articles.append({
            "csv_index": idx,                      # posició real a la taula completa (per eliminar)
            "ref": str(ref).strip(),
            "ref_interna": str(ref_int).strip(),
            "descripcio": str(desc).strip(),
            "stock": stock if stock else "0",
            "ubicacio": ubicacio if ubicacio else "-",
        })

    return render_template("articles.html", articles=articles, cerca=cerca, pagina=pagina, pagines=pagines,
                           total=total, total_catalog=total_catalog,
                           primer=(inici + 1) if total else 0, ultim=inici + len(articles))

@articles_bp.route("/afegir_article", methods=["POST"])
def afegir_article():
    ref = request.form.get("ref", "").strip()
    ref_int = request.form.get("ref_interna", "").strip()
    desc = request.form.get("descripcio", "").strip()
    stock = request.form.get("stock", "0").strip()
    ubicacio = request.form.get("ubicacio", "").strip()

    df = carregar_articles()
    nou_article = pd.DataFrame([{
        "Ref": ref,
        "Ref_Interna": ref_int,
        "Descripcio": desc,
        "Stock": stock,
        "Ubicacio": ubicacio
    }])
    
    df = pd.concat([df, nou_article], ignore_index=True)
    guardar_articles(df)
    
    return redirect(url_for("articles.vista_articles"))

@articles_bp.route("/eliminar_article", methods=["POST"])
def eliminar_article():
    idx = int(request.form.get("csv_index"))
    df = carregar_articles()
    if 0 <= idx < len(df):
        df = df.drop(index=idx).reset_index(drop=True)
        guardar_articles(df)
    # Torna a la mateixa cerca i pàgina on eres (url_for ignora els valors buits).
    return redirect(url_for("articles.vista_articles",
                            cerca=request.form.get("cerca") or None,
                            pagina=request.form.get("pagina", type=int) or None))

@articles_bp.route("/importar_articles", methods=["POST"])
def importar_articles():
    if 'fitxer_excel' not in request.files:
        return redirect(url_for("articles.vista_articles"))
    
    file = request.files['fitxer_excel']
    if file.filename == '':
        return redirect(url_for("articles.vista_articles"))

    try:
        if file.filename.endswith('.csv'):
            df_nou = pd.read_csv(file, dtype=str).fillna("")
        else:
            df_nou = pd.read_excel(file, dtype=str).fillna("")

        columnes_map = {}
        for col in df_nou.columns:
            c_clean = col.strip().lower()
            if "interna" in c_clean or "int" in c_clean:
                columnes_map[col] = "Ref_Interna"
            elif "desc" in c_clean or "nom" in c_clean:
                columnes_map[col] = "Descripcio"
            elif "stock" in c_clean or "cant" in c_clean or "quant" in c_clean:
                columnes_map[col] = "Stock"
            elif "ubic" in c_clean or "prestatge" in c_clean or "magatzem" in c_clean:
                columnes_map[col] = "Ubicacio"
            elif "ref" in c_clean or "codi" in c_clean or "article" in c_clean:
                columnes_map[col] = "Ref"

        df_nou = df_nou.rename(columns=columnes_map)

        for c in ["Ref", "Ref_Interna", "Descripcio", "Stock", "Ubicacio"]:
            if c not in df_nou.columns:
                df_nou[c] = ""

        df_nou = df_nou[["Ref", "Ref_Interna", "Descripcio", "Stock", "Ubicacio"]]

        df_existent = carregar_articles()
        df_final = pd.concat([df_existent, df_nou], ignore_index=True).drop_duplicates(subset=["Ref"], keep="last")
        
        guardar_articles(df_final)

    except Exception as e:
        print(f"Error en importar Excel: {e}")

    return redirect(url_for("articles.vista_articles"))

@articles_bp.route("/exportar_articles", methods=["GET"])
def exportar_articles():
    df = carregar_articles()

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Articles')
    
    output.seek(0)
    
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="cataleg_articles.xlsx"
    )
