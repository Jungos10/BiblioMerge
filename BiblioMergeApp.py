# -------------------- PARTE 1: CARGAR FICHEROS --------------------

import streamlit as st
import pandas as pd
import matplotlib.pyplot as plt
from collections import defaultdict
import io
import time  # <- necesario para el spinner
import tempfile
import gc

from wos_author_ids import enriquecer_autores_wos

# -------------------- FUNCIONES DE TRATAMIENTO DE AUTORES --------------------

def _bm_texto(valor):
    return "" if pd.isna(valor) else str(valor)


def _bm_posiciones(valor):
    texto = _bm_texto(valor)
    return [x.strip() for x in texto.split(";")] if texto.strip() else []


def leer_wos_bm(archivos):
    """Parser empleado en las pruebas WoS; conserva las entradas RI y OI."""
    todos_registros = []
    campos_multiples = {"AU", "AF", "CR"}
    for file in archivos:
        registro_actual = {}
        ultimo_campo = None
        lines = file.getvalue().decode("utf-8-sig", errors="replace").splitlines()
        for linea in lines:
            if linea.startswith(("FN ", "VR ")):
                continue
            if linea.strip() in ("ER", "EF"):
                if registro_actual:
                    todos_registros.append(registro_actual)
                    registro_actual = {}
                    ultimo_campo = None
                continue
            if not linea.strip():
                continue
            campo, valor = linea[:2].strip(), linea[3:].strip()
            if not campo:
                if ultimo_campo is not None:
                    separador = "; " if ultimo_campo in campos_multiples else " "
                    registro_actual[ultimo_campo] += separador + valor
            else:
                separador = "; " if campo in campos_multiples else " "
                if campo in registro_actual:
                    registro_actual[campo] += separador + valor
                else:
                    registro_actual[campo] = valor
                ultimo_campo = campo
        if registro_actual:
            todos_registros.append(registro_actual)
    return pd.DataFrame(todos_registros)


def enriquecer_wos_bm(dfwos):
    """No bloquea la fusión si algún registro no permite alinear AU y AF.

    Solo se enriquece el subconjunto estructuralmente válido. Cada documento
    excluido conserva AU/AF y recibe posiciones de ID vacías, nunca inferidas.
    """
    dfwos = dfwos.copy()
    for col in ("AU", "AF"):
        if col not in dfwos:
            dfwos[col] = ""
    if not dfwos.index.is_unique:
        raise ValueError("WoS records must have unique row indexes.")
    au = dfwos["AU"].map(_bm_posiciones)
    af = dfwos["AF"].map(_bm_posiciones)
    validos = pd.Series(
        [len(a) == len(b) and all(a) and all(b) for a, b in zip(au, af)],
        index=dfwos.index, dtype=bool
    )
    salida = dfwos.copy()
    salida["Author(s) ID"] = ["; ".join([""] * len(a)) for a in au]
    if validos.any():
        ids = enriquecer_autores_wos(dfwos.loc[validos, :])
        salida.loc[validos, "Author(s) ID"] = ids["Author(s) ID"]
    return salida, int((~validos).sum())


def _bm_apariciones(df):
    """Devuelve apariciones por posición, conservando huecos de los IDs.

    Si AU, AF o ID no se pueden alinear, no se asigna automáticamente
    ningún ID de ese registro. No se altera el campo de origen.
    """
    for idx, fila in df.iterrows():
        au = _bm_posiciones(fila.get("Authors", ""))
        af = _bm_posiciones(fila.get("Author full names", ""))
        texto_ids = _bm_texto(fila.get("Author(s) ID", ""))
        ids = [x.strip() for x in texto_ids.split(";")]
        if not texto_ids.strip():
            ids = [""] * len(au)
        alineado = len(au) == len(af) == len(ids) and all(au) and all(af)
        if not alineado:
            ids = [""] * len(au)
        if len(af) != len(au):
            af = [""] * len(au)
        # Una misma clave en dos posiciones de un documento no es inequívoca.
        conteo = defaultdict(int)
        for id_ in ids:
            if id_:
                conteo[id_] += 1
        for pos, (nombre, largo, id_) in enumerate(zip(au, af, ids)):
            if nombre:
                yield idx, pos, nombre, largo, (
                    id_ if id_ and conteo[id_] == 1 else ""
                ), _bm_texto(fila.get("Source", "")).casefold()


def crear_df_conversion(df):
    """Unifica variantes con el mismo ID; no establece equivalencias Scopus-WoS."""
    codigos_autores = {}
    sin_id = []
    for idx, pos, autor, largo, codigo, fuente in _bm_apariciones(df):
        if not codigo:
            sin_id.append({"Authors": autor, "Author full names": largo,
                           "Indexes": idx, "Positions": pos})
            continue
        dato = codigos_autores.setdefault(codigo, {
            "autor": autor, "nombre_largo": largo, "fuente": fuente,
            "registros": [], "posiciones": [], "articles": 0
        })
        dato["registros"].append(idx)
        dato["posiciones"].append(pos)
        dato["articles"] += 1

    # Conservar la prioridad de las grafías Scopus y, dentro de cada
    # origen, la precedencia por número de apariciones.
    ocupados = set()
    bases = {dato["autor"] for dato in codigos_autores.values()}
    orden = sorted(codigos_autores, key=lambda codigo: (
        codigos_autores[codigo]["fuente"] != "scopus",
        -codigos_autores[codigo]["articles"]
    ))
    for codigo in orden:
        dato = codigos_autores[codigo]
        base = dato["autor"]
        nuevo = base
        n = 0
        while nuevo in ocupados or (n > 0 and nuevo in bases):
            n += 1
            nuevo = f"{base}_{n}"
        ocupados.add(nuevo)
        dato["autor"] = nuevo

    columnas = ["Authors", "Author full names", "Author(s) ID",
                "Indexes", "Positions", "Articles"]
    data = [{
        "Authors": d["autor"], "Author full names": d["nombre_largo"],
        "Author(s) ID": codigo,
        "Indexes": ";".join(map(str, d["registros"])),
        "Positions": ";".join(map(str, d["posiciones"])),
        "Articles": d["articles"],
    } for codigo, d in codigos_autores.items()]
    df_conversion = pd.DataFrame(data, columns=columnas)

    # Las apariciones sin ID se mantienen en las tablas para su revisión,
    # también cuando otros coautores del mismo documento sí tienen ID.
    if sin_id:
        df_sin_id = (
            pd.DataFrame(sin_id)
            .groupby(["Authors", "Author full names"], dropna=False)
            .agg(Indexes=("Indexes", lambda x: "; ".join(map(str, x))),
                 Positions=("Positions", lambda x: "; ".join(map(str, x))),
                 Articles=("Indexes", "count"))
            .reset_index()
        )
        df_sin_id["Author(s) ID"] = ""
        df_sin_id = df_sin_id[columnas]
    else:
        df_sin_id = pd.DataFrame(columns=columnas)
        df_sin_id["Articles"] = df_sin_id["Articles"].astype(int)
    df_conversion["Articles"] = df_conversion["Articles"].astype(int)
    return df_conversion, df_sin_id


def realizar_reemplazos(df, df_conversion):
    """Aplica las grafías por índice y posición, no por el primer nombre encontrado."""
    total_reemplazos = 0
    for _, row in df_conversion.iterrows():
        registros = [int(reg) for reg in row["Indexes"].split(";")]
        posiciones = [int(pos) for pos in row["Positions"].split(";")]
        for registro, posicion in zip(registros, posiciones):
            autores = _bm_posiciones(df.at[registro, "Authors"])
            if posicion >= len(autores):
                raise ValueError("Author position no longer matches the original record.")
            nuevo = row["Authors"]
            if autores[posicion] != nuevo:
                autores[posicion] = nuevo
                df.at[registro, "Authors"] = "; ".join(autores)
                total_reemplazos += 1
    return df, total_reemplazos


def aplicar_depuracion_autores(df_final, autores, tabla):
    """Distingue filas con ID de filas sin ID, aunque los nombres sean idénticos.

    Solo se aceptan coincidencias inequívocas con la tabla de la sesión.
    Los índices/posiciones se toman de la tabla interna, no del Excel editado.
    """
    clave = ["Authors", "Author full names", "Author(s) ID"]
    requeridas = set(clave + ["New Author"])
    if not requeridas.issubset(tabla.columns):
        raise ValueError("Download the current Authors debugging table again.")

    lookup = defaultdict(list)
    for _, fila in autores.iterrows():
        lookup[tuple(_bm_texto(fila[c]).strip() for c in clave)].append(fila)
    cambios = {}
    for _, fila in tabla.iterrows():
        nuevo = _bm_texto(fila["New Author"]).strip()
        if not nuevo or nuevo == "0-change-0":
            continue
        key = tuple(_bm_texto(fila[c]).strip() for c in clave)
        coincidencias = lookup.get(key, [])
        if len(coincidencias) != 1:
            raise ValueError("Author row not found or ambiguous. Use the current debugging table.")
        match = coincidencias[0]
        if ";" in nuevo:
            raise ValueError("New Author must contain only one author name, without semicolons.")
        indices = [int(i) for i in str(match["Indexes"]).split(";")]
        pos = [int(p) for p in str(match["Positions"]).split(";")]
        if len(indices) != len(pos):
            raise ValueError("Invalid author positions in the internal table.")
        for idx, p in zip(indices, pos):
            autores_actuales = _bm_posiciones(df_final.at[idx, "Authors"])
            if p >= len(autores_actuales):
                raise ValueError("Author position outside the current document.")
            if (idx, p) in cambios and cambios[idx, p] != nuevo:
                raise ValueError("Conflicting manual changes for the same author position.")
            cambios[idx, p] = nuevo

    # Validar todo el Excel antes de cambiar ninguna aparición.
    for (idx, p), nuevo in cambios.items():
        actuales = _bm_posiciones(df_final.at[idx, "Authors"])
        actuales[p] = nuevo
        df_final.at[idx, "Authors"] = "; ".join(actuales)
    return df_final, len(cambios)


st.set_page_config(page_title="BiblioMerge", layout="wide")

# CABECERA STICKY VISUAL (HTML + CSS)

st.markdown("""
<style>
html, body, .main {
    margin-top: 0 !important;
    padding-top: 0 !important;
}

header, .block-container {
    padding-top: 0 !important;
    margin-top: 0 !important;
}

.cabecera-sticky {
    position: fixed;
    top: 0;
    width: 100%;
    background-color: white;
    z-index: 100;
    box-shadow: 0 2px 5px rgba(0,0,0,0.1);
    padding: 3.5rem 2rem 0.8rem 2rem;
    font-family: sans-serif;
    position: relative;
}

.titulo-cabecera {
    font-size: 2.0rem;
    font-weight: bold;
    margin-bottom: 0.3rem;
    text-align: center;
}

.subtitulo-cabecera {
    font-size: 1rem;
    margin-bottom: 0.5rem;
    text-align: center;
}

.recursos-cabecera {
    position: absolute;
    top: 4.0rem;
    right: 5rem;
    text-align: left;
    font-size: 0.95rem;
}

.recursos-cabecera a {
    display: block;
    color: #0066cc;
    text-decoration: none;
    margin-bottom: 0.2rem;
}

.espaciador-cabecera {
    height: 30px;
}

.autores-cabecera {
    position: absolute;
    top: 4.5rem;
    left: 2rem;
    font-size: 0.9rem;
    color: #555;
}
</style>

<div class="cabecera-sticky">
    <div class="autores-cabecera">👤 Diez-Junguitu, D.<br>👤 Peña-Cerezo, M.A.
                                <div class="article-link">
                                  <a href="https://doi.org/10.1016/j.joi.2026.101770" target="_blank">🧾 App description Article</a>
                                </div>
                              </div>
    <div class="titulo-cabecera">📚 BiblioMerge</div>
    <div class="subtitulo-cabecera">
        Merges Scopus and WoS bibliographic data into formats compatible with Biblioshiny, Bibexcel, VOSviewer, SciMAT, and ScientoPy
    </div>
    <div class="recursos-cabecera">
        <a href="https://drive.google.com/file/d/14fs-k1rZwg-cs9La7scHAsq8bTejab9J/view?usp=sharing" target="_blank">📘 User Guide</a>
        <a href="https://drive.google.com/file/d/1IiwnztCM6smdVu6_GSV36R0SdMXGmR5x/view?usp=sharing" target="_blank">🎬 Video demo</a>
        <a href="https://drive.google.com/drive/folders/1g3nKWgMOz_s6ccvkY8h4PboDyj3JKZEc?usp=sharing" target="_blank">📁 Training Files</a>
    </div>
</div>

<div class="espaciador-cabecera"></div>
""", unsafe_allow_html=True)

# Dividir en columna izquierda (menú), separador visual, y columna derecha (informes)
col1, col_sep, col2 = st.columns([1, 0.1, 1])  # Puedes ajustar proporciones

# Separador visual con altura relativa grande para que recorra la pantalla
with col_sep:
    st.markdown(
        """
        <div style='
            background-color: #f0f2f6;
            height: 100vh;
            min-height: 600px;
            width: 100%;
            border-radius: 0.5rem;
        '></div>
        """,
        unsafe_allow_html=True
    )

with col1:
    cols_menu = st.columns([5, 1])  # 5: espacio del texto, 1: botón alineado a la derecha

    with cols_menu[0]:
        st.markdown("### 🎛️ App Control Panel")
        st.markdown("<div style='margin-bottom: 1.5rem;'></div>", unsafe_allow_html=True)

    with cols_menu[1]:
        if st.button("🔁 Reset All", key="btn_reset", type="primary"):
            st.session_state.clear()
            st.rerun()

with col2:
    st.markdown("### 📊 Results & Downloads Panel")
        
# Inicializar estados
if "procesado" not in st.session_state:
    st.session_state["procesado"] = False
if "fusion_en_proceso" not in st.session_state:
    st.session_state["fusion_en_proceso"] = False
if "fusion_completada" not in st.session_state:
    st.session_state["fusion_completada"] = False
    #st.session_state["fusion_completada"] = True


# BLOQUE 1 – Subida de archivos y botón de inicio (solo si no se ha procesado)
if not st.session_state["procesado"]:
    with col1:
        scopus_files = st.file_uploader("⬆️ Upload Scopus Files (CSV)", type="csv", accept_multiple_files=True)
        wos_files = st.file_uploader("⬆️ Upload WoS Files (TXT)", type="txt", accept_multiple_files=True)

        col_boton, _ = st.columns([1, 1])
        with col_boton:
            if st.button("🔄 Start Merge", key="btn_iniciar", use_container_width=True):
                if scopus_files and wos_files:
                    st.session_state["scopus_files"] = scopus_files
                    st.session_state["wos_files"] = wos_files
                    st.session_state["fusion_en_proceso"] = True
                    st.session_state["procesado"] = True
       
                    st.rerun()
                else:
                    st.warning("You must upload both Scopus and WoS files before starting")

        
    # Mostrar archivos cargados en la columna derecha
    with col2:
        if scopus_files:
            st.markdown(f"**📄 Uploaded Scopus Files ({len(scopus_files)}):**")
            for f in scopus_files:
                st.markdown(f"- {f.name}")
        if wos_files:
            st.markdown(f"**📄 Uploaded WoS Files ({len(wos_files)}):**")
            for f in wos_files:
                st.markdown(f"- {f.name}")


# BLOQUE 2 – Fusión de archivos con spinner y mensajes

if st.session_state.get("fusion_en_proceso", False):
    st.session_state["start_time"] = time.time()
    with col1:
        mensaje_proceso = st.empty()
        st.session_state["mensaje_proceso"] = mensaje_proceso

        with st.spinner("🔄 Merging files and cleaning records..."):
            mensaje_proceso.info("✅ **Merge started successfully. Processing data...**")
      
        scopus_files = st.session_state["scopus_files"]
        wos_files = st.session_state["wos_files"]
    
    
        # --- SCOPUS ---
        dfsco_list = []
        for file in scopus_files:
            df = pd.read_csv(file, dtype={"Author(s) ID": str})
            dfsco_list.append(df)
        dfsco = pd.concat(dfsco_list, ignore_index=True)
        dfsco['Author full names'] = dfsco['Author full names'].str.replace(r'\s*\(\d+\)', '', regex=True)
        dfsco['Source'] = 'scopus'
    
                   
        # --- WoS: lectura y enriquecimiento previo a la fusión ---
        dfwos = leer_wos_bm(wos_files)
        if dfwos.empty:
            st.error("No valid WoS records were found in the uploaded files.")
            st.stop()
        dfwos, wos_desalineados = enriquecer_wos_bm(dfwos)
        st.session_state["wos_desalineados"] = wos_desalineados

        # Guardar en session_state una vez procesados todos los archivos
        st.session_state["dfsco"] = dfsco
        st.session_state["dfwos"] = dfwos
        st.session_state["num_dfsco"] = dfsco.shape[0]
        st.session_state["num_dfwos"] = dfwos.shape[0]
                                       




# -------------------- PARTE 2: FUSIÓN, INFORMES PRELIMINARES Y TABLAS DEPURACIÓN --------------------
# -------------------- PARTE 2: PROCESAMIENTO Y FUSIÓN --------------------
# BLOQUE 3 – Proceso de fusión real

if st.session_state.get("fusion_en_proceso", False):

 
    
    # ---------IMPORTAMOS AMBOS ARCHIVOS, MAPEAMOS, Y LOS UNIMOS. ADECUAMOS UN CAMPO DE IDENTIFICACIÓN Y LIMPIAMOS CAMPOS CON 'NaN'-----

        # Mapeamos el archivo WOS(dfwos) con el archivo Scopus (dfsco)
        mapping = {'AU': 'Authors' ,'AF': 'Author full names','TI': 'Title', 'PY': 'Year',
                   'SO': 'Source title', 'VL': 'Volume', 'IS': 'Issue', 'CR': 'References', 'BP': 'Page start',
                   'EP': 'Page end', 'PG': 'Page count', 'TC': 'Cited by', 'DI': 'DOI',
                   'C3': 'Affiliations', 'AB': 'Abstract', 'DE': 'Author Keywords', 'ID': 'Index Keywords',
                   'FX': 'Funding Texts', 'RP': 'Correspondence Address',
                   'PU': 'Publisher', 'SN': 'ISSN', 'LA': 'Language of Original Document',
                   'J9': 'Abbreviated Source Title', 'DT': 'Document Type', 'UT': 'EID', 'C1': 'Authors with affiliations',
                   'Author(s) ID': 'Author(s) ID'}
    
        dfwos = st.session_state.get("dfwos")
        dfsco = st.session_state.get("dfsco")
        
        dfwos_selected = dfwos.rename(columns=mapping)
        dfwos_selected = dfwos_selected[[col for col in mapping.values() if col in dfwos_selected.columns]]
    
        dfwos_selected['Source'] = 'WOS'
        df_concatenated = pd.concat([dfsco, dfwos_selected], ignore_index=True)
        # df_concatenated.fillna('', inplace=True) Fallo el 15/04/2026 por nueva versión Pandas y motivó las dos siguientes lineas y de la 277 a la 336
        text_cols = df_concatenated.select_dtypes(include=['object', 'string']).columns
        df_concatenated[text_cols] = df_concatenated[text_cols].fillna('')
    
        # EID
        if 'EID' in df_concatenated.columns:
            df_concatenated['EID'] = (
                df_concatenated['EID']
                .astype("string")
                .fillna("")
                .str.replace('WOS:', '2-w-', regex=False)
            )
        
        # Transformar todo en minúsculas salvo excepciones
        excepciones = ['Year', 'Cited by', 'Volume', 'Page count', 'Issue', 'Art.No.', 'Page start', 'Page end', 'Author(s) ID']
        
        for columna in df_concatenated.columns:
            if columna not in excepciones and (
                pd.api.types.is_object_dtype(df_concatenated[columna]) or
                pd.api.types.is_string_dtype(df_concatenated[columna])
            ):
                df_concatenated[columna] = df_concatenated[columna].astype("string").fillna("").str.lower()
        
        # References
        if 'References' in df_concatenated.columns:
            df_concatenated['References'] = (
                df_concatenated['References']
                .astype("string")
                .fillna("")
                .str.replace(",,", ",", regex=False)
            )
        
        # Reemplazos de caracteres problemáticos
        sustituciones = {
            "‘": "'", "’": "'", "–": "-", "“": '"', "”": '"', "ε": "e", "ℓ": "l", "γ": "y", ",,": ",",
            "ï": "i", "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "ñ": "n", "ü": "u", "š": "s",
            "ř": "r", "ö": "o", "ņ": "n", "ç": "c", "ć": "c", "ş": "s", "ã": "a", "â": "a", "ń": "n",
            "ż": "z", "ė": "e", "č": "c", "ß": "B", "ä": "a", "ê": "e", "ł": "t", "ı": "i", "å": "a",
            "ą": "a", "ĭ": "i", "ø": "o", "ý": "y", "≥": ">=", "≤": "<=", "è": "e", "ǐ": "i", "—": "-",
            "×": "x", "‐": "-"
        }
        
        text_cols = [
            col for col in df_concatenated.columns
            if pd.api.types.is_object_dtype(df_concatenated[col]) or
               pd.api.types.is_string_dtype(df_concatenated[col])
        ]
        
        for col in text_cols:
            df_concatenated[col] = df_concatenated[col].astype("string").fillna("")
        
        for old, new in sustituciones.items():
            for col in text_cols:
                if col != 'Author(s) ID':
                    df_concatenated[col] = df_concatenated[col].str.replace(old, new, regex=False)
        
        # Limpieza adicional de 'Authors'
        if 'Authors' in df_concatenated.columns:
            df_concatenated['Authors'] = (
                df_concatenated['Authors']
                .astype("string")
                .fillna("")
                .str.replace(".-", ".", regex=False)
                .str.replace(r'[.,]', '', regex=True)
            )
    
        # ----- FASE 1: Eliminación de duplicados con DOI -----
        df_sin_vacios = df_concatenated[df_concatenated['DOI'] != '']
        duplicados_doi = df_sin_vacios[df_sin_vacios.duplicated(subset=['DOI'], keep=False)]
        indices_a_eliminar_doi = set()
        for doi, group in duplicados_doi.groupby('DOI'):
            if 'scopus' in group['Source'].values:
                indices_a_eliminar_doi.update(group[group['Source'] != 'scopus'].index)
            else:
                indices_a_eliminar_doi.update(group.index[1:])
        duplicados_doi_final = df_concatenated.loc[df_concatenated.index.isin(indices_a_eliminar_doi)].copy()
        df_concatenated = df_concatenated.drop(list(indices_a_eliminar_doi), errors='ignore')
    
        # ----- FASE 2: Eliminación de duplicados sin DOI -----
        df_concatenated['A_T_Y'] = (
            df_concatenated['Authors'].fillna("").str[:3] +
            df_concatenated['Title'].fillna("").str[:8] +
            df_concatenated['Abstract'].fillna("").str[:6]
        ).str.lower()
        duplicados_sin_doi = df_concatenated[df_concatenated.duplicated(subset=['A_T_Y'], keep=False)]
        indices_a_eliminar_sin_doi = set()
        for key, group in duplicados_sin_doi.groupby('A_T_Y'):
            tiene_doi = group['DOI'] != ''
            if tiene_doi.any():
                indices_a_eliminar_sin_doi.update(group[~tiene_doi].index)
            else:
                if 'scopus' in group['Source'].values:
                    indices_a_eliminar_sin_doi.update(group[group['Source'] != 'scopus'].index)
                else:
                    indices_a_eliminar_sin_doi.update(group.index[1:])
        duplicados_sin_doi_final = df_concatenated.loc[df_concatenated.index.isin(indices_a_eliminar_sin_doi)].copy()
        df_concatenated = df_concatenated.drop(list(indices_a_eliminar_sin_doi), errors='ignore')
        df_concatenated.drop(columns=['A_T_Y'], inplace=True)
    
        df_concatenated_sin_duplicados = df_concatenated.copy()
        duplicados_final = pd.concat([duplicados_doi_final, duplicados_sin_doi_final], ignore_index=True)
    
    
        # -------- IDENTIFICACIÓN Y TABLA DE AUTORES (SCOPUS + WOS) --------
        df_conversion, df_autores_sin_cod = crear_df_conversion(df_concatenated_sin_duplicados)
        df_concatenated_sin_duplicados, total_reemplazos = realizar_reemplazos(
            df_concatenated_sin_duplicados, df_conversion
        )
        autores = pd.concat([df_conversion, df_autores_sin_cod], ignore_index=True)
        autores['New Author'] = '0-change-0'

    
    
        from collections import defaultdict
    
        # -------- AUTHOR KEYWORDS ----------
        author_keywords_dict = defaultdict(list)
        for index, row in df_concatenated_sin_duplicados.iterrows():
            author_keywords = row['Author Keywords'].split(';')
            for position, keyword in enumerate(author_keywords):
                if keyword.strip():
                    author_keywords_dict[keyword.strip()].append((index, position))
    
        author_keywords_list = []
        author_indices_list = []
        author_posiciones_list = []
        author_conteo_list = []
    
        for keyword, apariciones in author_keywords_dict.items():
            author_keywords_list.append(keyword)
            indices, posiciones = zip(*apariciones)
            indices_str = ';'.join(map(str, indices))
            posiciones_str = ';'.join(map(str, posiciones))
            author_indices_list.append(indices_str)
            author_posiciones_list.append(posiciones_str)
            author_conteo_list.append(len(apariciones))
    
        df_author_keywords = pd.DataFrame({
            'Author Keyword': author_keywords_list,
            'Indexes': author_indices_list,
            'Positions': author_posiciones_list,
            'Count': author_conteo_list
        })
        df_author_keywords['New Keyword'] = '0-change-0'
    
        # -------- INDEX KEYWORDS ----------
        index_keywords_dict = defaultdict(list)
        for index, row in df_concatenated_sin_duplicados.iterrows():
            index_keywords = row['Index Keywords'].split(';')
            for position, keyword in enumerate(index_keywords):
                if keyword.strip():
                    index_keywords_dict[keyword.strip()].append((index, position))
    
        index_keywords_list = []
        index_indices_list = []
        index_posiciones_list = []
        index_conteo_list = []
    
        for keyword, apariciones in index_keywords_dict.items():
            index_keywords_list.append(keyword)
            indices, posiciones = zip(*apariciones)
            index_indices_list.append(';'.join(map(str, indices)))
            index_posiciones_list.append(';'.join(map(str, posiciones)))
            index_conteo_list.append(len(apariciones))
    
        df_index_keywords = pd.DataFrame({
            'Index Keywords': index_keywords_list,
            'Indexes': index_indices_list,
            'Positions': index_posiciones_list,
            'Count': index_conteo_list
        })
        df_index_keywords['New Keyword'] = '0-change-0'
    
        # -------- CITED REFERENCES ----------
        references_dict = defaultdict(list)
        for index, row in df_concatenated_sin_duplicados.iterrows():
            references = row['References'].split(';')
            for position, reference in enumerate(references):
                if reference.strip():
                    references_dict[reference.strip()].append((index, position))
    
        reference_list = []
        indices_list = []
        positions_list = []
        count_list = []
    
        for reference, apariciones in references_dict.items():
            reference_list.append(reference)
            indices, posiciones = zip(*apariciones)
            indices_list.append(';'.join(map(str, indices)))
            positions_list.append(';'.join(map(str, posiciones)))
            count_list.append(len(apariciones))
    
        df_references_info = pd.DataFrame({
            'References': reference_list,
            'Indexes': indices_list,
            'Positions': positions_list,
            'Count': count_list
        })
        df_references_info['New Reference'] = '0-change-0'
    
    
        df_final = df_concatenated_sin_duplicados.copy()
    
        # Convertir campos numéricos y rellenar vacíos
        df_final[['Volume', 'Cited by', 'Page count', 'Year']] = df_final[['Volume', 'Cited by', 'Page count', 'Year']].apply(pd.to_numeric, errors='coerce')
        df_final[['Volume', 'Cited by', 'Page count', 'Year']] = df_final[['Volume', 'Cited by', 'Page count', 'Year']].fillna(0)
        df_final[['Volume', 'Cited by', 'Page count', 'Year']] = df_final[['Volume', 'Cited by', 'Page count', 'Year']].astype(int)

         # Guardar para usar luego
        st.session_state["df_final"] = df_final
        
        # Guardar conteos clave para informes
        st.session_state["num_duplicados_final"] = duplicados_final.shape[0]
        #st.session_state["num_duplicados_sin_doi"] = duplicados_sin_doi_final.shape[0]
        st.session_state["num_df_final"] = df_final.shape[0]

        # Guardar los dataframes necesarios para informes y exportación
        st.session_state["duplicados_final"] = duplicados_final
        st.session_state["duplicados_sin_doi_final"] = duplicados_sin_doi_final
        st.session_state["autores"] = autores
        st.session_state["df_author_keywords"] = df_author_keywords
        st.session_state["df_index_keywords"] = df_index_keywords
        st.session_state["df_references_info"] = df_references_info

        # Guardar top valores para histogramas (no guardar los DataFrames enteros)
        st.session_state["top_autores"] = autores.nlargest(20, 'Articles')[['Authors', 'Articles']].values.tolist()
        st.session_state["top_authkw"] = df_author_keywords.nlargest(25, 'Count')[['Author Keyword', 'Count']].values.tolist()
        st.session_state["top_indexkw"] = df_index_keywords.nlargest(25, 'Count')[['Index Keywords', 'Count']].values.tolist()

        # ---- Liberar memoria innecesaria tras guardar en session_state ----
        del dfsco_list
        del dfwos_selected
        del df_concatenated
        del df_concatenated_sin_duplicados
        del df_sin_vacios
        
        del duplicados_doi
        del duplicados_sin_doi
        del duplicados_doi_final
        del duplicados_sin_doi_final
        del indices_a_eliminar_doi
        del indices_a_eliminar_sin_doi
        
        del df_autores_sin_cod
        del df_conversion
        
        del author_keywords_dict
        del index_keywords_dict
        del references_dict

        # Librería que fuerza la limpieaza de lo borrado
        gc.collect()

        # Generación de archivos Excel para descarga
        import io
    
        output_fusion = io.BytesIO()
        output_duplicados = io.BytesIO()
        output_tablas = io.BytesIO()
    
        # Recuperar los DataFrames necesarios
        df_final = st.session_state.get("df_final")
        duplicados_final = st.session_state.get("duplicados_final")
        autores = st.session_state.get("autores")
        df_author_keywords = st.session_state.get("df_author_keywords")
        df_index_keywords = st.session_state.get("df_index_keywords")
        df_references_info = st.session_state.get("df_references_info")
        
        # Fichero Scopus+WOS
        with pd.ExcelWriter(output_fusion, engine='xlsxwriter') as writer:
            df_final.to_excel(writer, index=False)
    
        # Fichero de duplicados
        with pd.ExcelWriter(output_duplicados, engine='xlsxwriter') as writer:
            duplicados_final.to_excel(writer, index=False)
    
        # Fichero de tablas para depuración
        with pd.ExcelWriter(output_tablas, engine='xlsxwriter') as writer:
            autores.to_excel(writer, sheet_name='Authors', index=False)
            df_author_keywords.to_excel(writer, sheet_name='Author Keywords', index=False)
            df_index_keywords.to_excel(writer, sheet_name='Index Keywords', index=False)
            df_references_info.to_excel(writer, sheet_name='Cited References', index=False)

        # Guardar archivos en session_state
        st.session_state["output_fusion_bytes"] = output_fusion.getvalue()
        st.session_state["output_duplicados_bytes"] = output_duplicados.getvalue()
        st.session_state["output_tablas_bytes"] = output_tablas.getvalue()

        # Finalizar estado
        #mensaje_proceso.empty()
        elapsed_time = int(time.time() - st.session_state["start_time"])
        with col1:
            st.markdown(
                "<div style='font-size: 3rem; text-align: center; margin: 1rem 0;'>✔️</div>",
                unsafe_allow_html=True
            )
            st.success(f"✅ Preliminary merge completed successfully in {elapsed_time} seconds")
            st.info("👉 What’s next? 🧪 Perform the debugging process using an external file, or 📦 generate the final files and report")

        st.session_state["fusion_en_proceso"] = False
        st.session_state["fusion_completada"] = True

        # Limpiar mensaje mostrado al inicio
        if "mensaje_proceso" in st.session_state:
            st.session_state["mensaje_proceso"].empty()
            st.session_state.pop("mensaje_proceso")

# -------------------- PARTE 2B: BOTONES DE DESCARGA + REPORTING PERSISTENTE --------------------

if (
    st.session_state.get("fusion_completada", False)
    and not st.session_state.get("depuracion_activada", False)
    and not st.session_state.get("parte4_generada", False)
):
    with col2:
        st.markdown("### 📥 Download Preliminary Files:")
        st.download_button("📥 Merge and Deduplicated dataset", st.session_state["output_fusion_bytes"], "Pre-Scopus+WOS.xlsx")
        st.download_button("📥 Removed Duplicates Records", st.session_state["output_duplicados_bytes"], "Scopus+WOS(deduplicated).xlsx")
        st.download_button("📥 Debugging Assistance Tables", st.session_state["output_tablas_bytes"], "Debugging-Tables.xlsx")
    
        # ----------- REPORTING FINAL DE FUSIÓN -----------
        st.markdown("### 📊 Merge Summary Report")
        st.write(f"**Scopus Records:** {st.session_state.get('num_dfsco', 0)}")
        st.write(f"**WoS Records:** {st.session_state.get('num_dfwos', 0)}")
        st.write(f"**Removed Duplicates:** {st.session_state.get('num_duplicados_final', 0)}")
        st.write(f"**Final Records:** {st.session_state.get('num_df_final', 0)}")
        if st.session_state.get("wos_desalineados", 0):
            st.warning(
                f"WoS author identifiers were not assigned in "
                f"{st.session_state['wos_desalineados']} records with unaligned AU/AF fields."
            )

        # Mostrar histogramas desde session_state
        def mostrar_histograma_top(lista_datos, titulo, xlabel, ylabel):
            if not lista_datos:
                st.warning(f"No hay datos para {titulo}.")
                return
            etiquetas, valores = zip(*lista_datos)
            fig, ax = plt.subplots(figsize=(8, 4))
            ax.bar(etiquetas, valores)
            ax.set_xlabel(xlabel)
            ax.set_ylabel(ylabel)
            ax.set_title(titulo)
            plt.xticks(rotation=90)
            st.pyplot(fig)
    
        st.subheader("👥 Top 20 Authors by Number of Articles")
        mostrar_histograma_top(
            st.session_state["top_autores"],
            "Top 20 Authors",
            "Autores",
            "Number of Articles"
        )
    
        st.subheader("🔑 Top 25 Author Keywords")
        mostrar_histograma_top(
            st.session_state["top_authkw"],
            "Top 25 Author Keywords",
            "Author Keywords",
            "Frecuency"
        )
    
        st.subheader("🔍 Top 25 Index Keywords")
        mostrar_histograma_top(
            st.session_state["top_indexkw"],
            "Top 25 Index Keywords",
            "Index Keywords",
            "Frecuency"
        )


                         
# -------------------- PARTE 3: DEPURACIÓN OPCIONAL ------------------------------

# Estados necesarios
if "parte4_generada" not in st.session_state:
    st.session_state["parte4_generada"] = False
if "parte4_en_proceso" not in st.session_state:
    st.session_state["parte4_en_proceso"] = False
if "procesado" not in st.session_state:
    st.session_state["procesado"] = False
if "fusion_en_proceso" not in st.session_state:
    st.session_state["fusion_en_proceso"] = True
if "depuracion_realizada" not in st.session_state:
    st.session_state["depuracion_realizada"] = False
if "depuracion_activada" not in st.session_state:
    st.session_state["depuracion_activada"] = False
if "depuracion_mensajes" not in st.session_state:
    st.session_state["depuracion_mensajes"] = []

# Mostrar bloque de depuracion si no se ha generado parte 4
if not st.session_state["parte4_generada"] and not st.session_state["parte4_en_proceso"]:

    with col1:
        st.markdown("""
        <div style='font-size: 1.75rem; font-weight: 600; margin-top: 1.5rem;'>
            🧪 Debugging of Authors/Keywords/References <span style='color: grey;'>(Optional)</span>
        </div>
        """, unsafe_allow_html=True)

    if st.session_state["procesado"] and not st.session_state["fusion_en_proceso"]:

        if st.session_state["depuracion_realizada"]:
            with col1:
                st.markdown(
                    "<div style='font-size: 3rem; text-align: center; margin: 1rem 0;'>✔️</div>",
                    unsafe_allow_html=True
                )
                st.success("🔍 Debugging completed! Check out the details in the Results & Downloads Panel")
                st.info("👉 What's next? You can now 📦 generate the final files and summary report")
        else:
            with col1:
                st.session_state["depuracion_activada"] = st.checkbox(
                    "🔍 Activate Debugging (Optional)",
                    value=st.session_state["depuracion_activada"]
                )

                if st.session_state["depuracion_activada"]:
                    st.markdown("Upload the Excel file with the conversion tables")
                    depuracion_file = st.file_uploader("📅 Debugging File", type=["xlsx"], key="uploader_depuracion")

                    if depuracion_file:
                        if st.button("✅ Apply Debugging"):
                            # Limpiar mensajes anteriores antes de comenzar nueva depuración
                            st.session_state["depuracion_mensajes"] = []

                            st.markdown("⏳ Applying debugging...")
                            
                            import tempfile
                            import pandas as pd

                            with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
                                tmp.write(depuracion_file.read())
                                tmp_path = tmp.name

                            df_final = st.session_state.get("df_final")
                            autores = st.session_state.get("autores")
                            df_author_keywords = st.session_state.get("df_author_keywords")
                            df_index_keywords = st.session_state.get("df_index_keywords")
                            df_references_info = st.session_state.get("df_references_info")

                            try:
                                # ---------- AUTHORS ----------
                                try:
                                    df_authors_table = pd.read_excel(
                                        tmp_path, sheet_name="Authors",
                                        dtype={"Author(s) ID": str}, keep_default_na=False
                                    )
                                    if df_authors_table.empty:
                                        st.session_state["depuracion_mensajes"].append(("warning", "❌ Authors debugging could not be applied because the sheet is empty", "Authors"))
                                    else:
                                        df_final, reemplazos_authors = aplicar_depuracion_autores(
                                            df_final, autores, df_authors_table
                                        )
                                        if reemplazos_authors:
                                            st.session_state["depuracion_mensajes"].append(("success", "✅ Authors debugging completed", "Authors"))
                                            st.session_state["depuracion_mensajes"].append(("info", f"ℹ️ {reemplazos_authors} replacements applied in Authors", "Authors"))
                                        else:
                                            st.session_state["depuracion_mensajes"].append(("warning", "❌ Authors debugging could not be applied because the conversion table in 'Authors' is not filled in", "Authors"))
                                except Exception as e:
                                    st.session_state["depuracion_mensajes"].append(("error", f"❌ Error in Authors debugging: {str(e)}", "Authors"))

                                # ---------- AUTHOR KEYWORDS ----------
                                try:
                                    df_ak = pd.read_excel(tmp_path, sheet_name="Author Keywords")
                                    if df_ak.empty:
                                        st.session_state["depuracion_mensajes"].append(("warning", "❌ Author Keywords debugging could not be applied because the sheet is empty", "Author Keywords"))
                                    elif df_ak.loc[0, 'New Keyword'] == "0-change-0":
                                        st.session_state["depuracion_mensajes"].append(("warning", "❌ Author Keywords debugging could not be applied because the conversion table is not filled in", "Author Keywords"))
                                    else:
                                        conteo_reemplazos_ak = 0
                                        for _, fila in df_ak.iterrows():
                                            if fila["New Keyword"] != "0-change-0":
                                                old_kw = fila["Author Keyword"]
                                                new_kw = fila["New Keyword"]
                                                fila_encontrada = df_author_keywords[df_author_keywords["Author Keyword"] == old_kw]
                                                if not fila_encontrada.empty:
                                                    indices = [int(i) for i in fila_encontrada["Indexes"].iloc[0].split(';')]
                                                    posiciones = [int(p) for p in fila_encontrada["Positions"].iloc[0].split(';')]
                                                    for idx, pos in zip(indices, posiciones):
                                                        kws = df_final.at[idx, "Author Keywords"].split(";")
                                                        if pos < len(kws):
                                                            kws[pos] = new_kw
                                                            df_final.at[idx, "Author Keywords"] = "; ".join(kws)
                                                            conteo_reemplazos_ak += 1
                                        st.session_state["depuracion_mensajes"].append(("success", "✅ Author Keywords debugging completed", "Author Keywords"))
                                        st.session_state["depuracion_mensajes"].append(("info", f"ℹ️ {conteo_reemplazos_ak} replacements applied in Author Keywords", "Author Keywords"))
                                except Exception as e:
                                    st.session_state["depuracion_mensajes"].append(("error", f"❌ Error in Author Keywords debugging: {str(e)}", "Author Keywords"))

                                # ---------- INDEX KEYWORDS ----------
                                try:
                                    df_ik = pd.read_excel(tmp_path, sheet_name="Index Keywords")
                                    if df_ik.empty:
                                        st.session_state["depuracion_mensajes"].append(("warning", "❌ Index Keywords debugging could not be applied because the sheet is empty", "Index Keywords"))
                                    elif df_ik.loc[0, 'New Keyword'] == "0-change-0":
                                        st.session_state["depuracion_mensajes"].append(("warning", "❌ Index Keywords debugging could not be applied because the conversion table is not filled in", "Index Keywords"))
                                    else:
                                        conteo_reemplazos_ik = 0
                                        for _, fila in df_ik.iterrows():
                                            if fila["New Keyword"] != "0-change-0":
                                                old_kw = fila["Index Keywords"]
                                                new_kw = fila["New Keyword"]
                                                fila_encontrada = df_index_keywords[df_index_keywords["Index Keywords"] == old_kw]
                                                if not fila_encontrada.empty:
                                                    indices = [int(i) for i in fila_encontrada["Indexes"].iloc[0].split(';')]
                                                    posiciones = [int(p) for p in fila_encontrada["Positions"].iloc[0].split(';')]
                                                    for idx, pos in zip(indices, posiciones):
                                                        kws = df_final.at[idx, "Index Keywords"].split(";")
                                                        if pos < len(kws):
                                                            kws[pos] = new_kw
                                                            df_final.at[idx, "Index Keywords"] = "; ".join(kws)
                                                            conteo_reemplazos_ik += 1
                                        st.session_state["depuracion_mensajes"].append(("success", "✅ Index Keywords debugging completed", "Index Keywords"))
                                        st.session_state["depuracion_mensajes"].append(("info", f"ℹ️ {conteo_reemplazos_ik} replacements applied in Index Keywords", "Index Keywords"))
                                except Exception as e:
                                    st.session_state["depuracion_mensajes"].append(("error", f"❌ Error in Index Keywords debugging: {str(e)}", "Index Keywords"))

                                # ---------- CITED REFERENCES ----------
                                try:
                                    df_refs = pd.read_excel(tmp_path, sheet_name="Cited References")
                                    if df_refs.empty:
                                        st.session_state["depuracion_mensajes"].append(("warning", "❌ Cited References debugging could not be applied because the sheet is empty", "Cited References"))
                                    elif df_refs.loc[0, 'New Reference'] == "0-change-0":
                                        st.session_state["depuracion_mensajes"].append(("warning", "❌ Cited References debugging could not be applied because the conversion table is not filled in", "Cited References"))
                                    else:
                                        conteo_reemplazos_refs = 0
                                        for _, fila in df_refs.iterrows():
                                            old_ref = fila["References"]
                                            new_ref = fila["New Reference"]
                                            if new_ref != "0-change-0":
                                                fila_encontrada = df_references_info[df_references_info["References"] == old_ref]
                                                if not fila_encontrada.empty:
                                                    indices = [int(i) for i in fila_encontrada["Indexes"].iloc[0].split(';')]
                                                    posiciones = [int(p) for p in fila_encontrada["Positions"].iloc[0].split(';')]
                                                    for idx, pos in zip(indices, posiciones):
                                                        refs = df_final.at[idx, "References"].split(";")
                                                        if pos < len(refs):
                                                            refs[pos] = "" if pd.isna(new_ref) else new_ref
                                                            df_final.at[idx, "References"] = "; ".join(ref.strip() for ref in refs)
                                                            conteo_reemplazos_refs += 1
                                        st.session_state["depuracion_mensajes"].append(("success", "✅ Cited References debugging completed", "Cited References"))
                                        st.session_state["depuracion_mensajes"].append(("info", f"ℹ️ {conteo_reemplazos_refs} replacements applied in Cited References", "Cited References"))
                                except Exception as e:
                                    st.session_state["depuracion_mensajes"].append(("error", f"❌ Error in Cited References debugging: {str(e)}", "Cited References"))

                                st.session_state["df_final"] = df_final
                                st.session_state["depuracion_realizada"] = True
                                st.rerun()

                            except Exception as e:
                                with col1:
                                    st.error(f"❌ General error while processing debugging: {str(e)}")

# -------------------- MOSTRAR RESULTADOS PERSISTENTES --------------------
if st.session_state.get("depuracion_realizada", False):
    with col2:
        bloques_ya_mostrados = set()
        for tipo, mensaje, bloque in st.session_state.get("depuracion_mensajes", []):
            if bloque not in bloques_ya_mostrados:
                st.markdown(f"**🧩 Debugging Block: {bloque}**")
                bloques_ya_mostrados.add(bloque)

            if tipo == "success":
                st.success(mensaje)
            elif tipo == "info":
                st.info(mensaje)
            elif tipo == "warning":
                st.warning(mensaje)
            elif tipo == "error":
                st.error(mensaje)

   

    
# -------------------- PARTE 4: GENERAR FICHEROS FINALES --------------------
    
import io
import base64
from datetime import datetime
import zipfile
import matplotlib.pyplot as plt


# Inicialización de estados (idéntico a Parte 1)
if "parte4_generada" not in st.session_state:
    st.session_state["parte4_generada"] = False
if "parte4_en_proceso" not in st.session_state:
    st.session_state["parte4_en_proceso"] = False

habilitar_parte4 = st.session_state.get("fusion_completada", False) or st.session_state.get("depuracion_realizada", False)

# 🔹 FASE 1 – Mostrar bloque de botón SOLO si aún no se ha pulsado
if not st.session_state["parte4_en_proceso"] and not st.session_state["parte4_generada"]:
    with col1:
        st.markdown(
            """
            <div style='font-size: 1.75rem; font-weight: 600; margin-top: 2rem;'>
                📁 Generation of Final Files and Summary Reports
            </div>
            """,
            unsafe_allow_html=True
        )

        if habilitar_parte4:
            st.markdown("You can now generate the final files based on merged and/or cleaned data.")

            col_btn_final, _ = st.columns([1, 1])
            with col_btn_final:
                if st.button("📦 Generate Final Files", key="btn_generar_finales", use_container_width=True):
                    st.session_state["parte4_en_proceso"] = True
                    st.session_state["depuracion_mensajes"] = []  # 💥 Esto limpia los mensajes
                    st.rerun()

# 🔹 FASE 2 – Ejecutar generación una vez
if st.session_state["parte4_en_proceso"] and not st.session_state["parte4_generada"]:
    df_final = st.session_state.get("df_final")

    # Generar Excel
    output_excel = io.BytesIO()
    df_final.to_excel(output_excel, index=False)
    st.session_state["parte4_excel_bytes"] = output_excel.getvalue()

    # Generar CSV
    output_csv = io.StringIO()
    df_final.to_csv(output_csv, index=False)
    st.session_state["parte4_csv_bytes"] = output_csv.getvalue()

    # Generar RIS
    def df_to_ris(df):
        ris_entries = []
        for _, row in df.iterrows():
            authors = str(row['Authors']).split(';')
            affiliations = str(row['Affiliations']).split(';')
            keywords = str(row['Author Keywords']).split(';')
            cited_by = f"Cited By: {row['Cited by']}" if not pd.isnull(row['Cited by']) else ''
            export_date = datetime.today().strftime('%d %B %Y')
            entry = "TY  - JOUR\n"
            entry += ''.join([f"AU  - {a.strip()}\n" for a in authors if a.strip()])
            entry += f"TI  - {row['Title']}\n"
            entry += f"PY  - {row['Year']}\n"
            entry += f"T2  - {row['Source title']}\n"
            entry += f"VL  - {row['Volume']}\n"
            entry += f"IS  - {row['Issue']}\n"
            entry += f"C7  - {row.get('Art. No.', '')}\n"
            entry += f"SP  - {row['Page start']}\n"
            entry += f"EP  - {row['Page end']}\n"
            entry += f"DO  - {row['DOI']}\n"
            entry += f"UR  - {row.get('Link', '')}\n"
            entry += ''.join([f"AD  - {aff.strip()}\n" for aff in affiliations if aff.strip()])
            entry += f"AB  - {row['Abstract']}\n"
            entry += ''.join([f"KW  - {kw.strip()}\n" for kw in keywords if kw.strip()])
            entry += f"PB  - {row['Publisher']}\n"
            entry += f"SN  - {row['ISSN']}\n"
            entry += f"LA  - {row['Language of Original Document']}\n"
            entry += f"J2  - {row['Abbreviated Source Title']}\n"
            entry += f"M3  - {row['Document Type']}\n"
            entry += f"DB  - {row['Source']}\n"
            entry += f"N1  - Export Date: {export_date}; {cited_by}\n"
            entry += "ER  -\n"
            ris_entries.append(entry)
        return "\n".join(ris_entries)

    ris_content = df_to_ris(df_final)
    st.session_state["parte4_ris_bytes"] = ris_content

    # Generar TXT + ZIP
    def generar_texto(df, campos_seleccionados, mapeo):
        texto = "VR 1.0\n"
        for _, row in df.iterrows():
            texto_registro = "PT J\n"
            campos_agregados = False
            for campo_df, campo_txt in mapeo.items():
                if campo_df in campos_seleccionados:
                    valor = row[campo_df]
                    if valor and str(valor).strip():
                        if campo_df in ['Authors', 'Author full names', 'References']:
                            elementos = str(valor).split('; ')
                            texto_registro += f"{campo_txt} {elementos[0]}\n"
                            texto_registro += ''.join([f"   {e}\n" for e in elementos[1:] if e.strip()])
                        else:
                            texto_registro += f"{campo_txt} {str(valor).replace('\n', '\n   ')}\n"
                        campos_agregados = True
            if campos_agregados:
                texto_registro += "ER\n\n"
                texto += texto_registro
        texto += "EF\n"
        return texto

    mapeo_codigos = {
        'Authors': 'AU', 'Author full names': 'AF', 'Title': 'TI', 'Source title': 'SO',
        'Language of Original Document': 'LA', 'Document Type': 'DT', 'Author Keywords': 'DE',
        'Index Keywords': 'ID', 'Abstract': 'AB', 'Correspondence Address': 'C1', 'Affiliations': 'C3',
        'References': 'CR', 'Cited by': 'TC', 'Publisher': 'PU', 'ISSN': 'SN',
        'Abbreviated Source Title': 'J9', 'Year': 'PY', 'Volume': 'VL', 'Issue': 'IS',
        'Page start': 'BP', 'Page end': 'EP', 'DOI': 'DI', 'Page count': 'PG',
        'Source': 'UT', 'Funding Texts': 'FX'
    }

    texto_global = generar_texto(df_final, list(mapeo_codigos.keys()), mapeo_codigos)
    st.session_state["parte4_txt_bytes"] = texto_global.encode()

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zipf:
        inicio = 0
        while inicio < len(df_final):
            fin = min(inicio + 500, len(df_final))
            texto_lote = generar_texto(df_final.iloc[inicio:fin], list(mapeo_codigos.keys()), mapeo_codigos)
            zipf.writestr(f"Final Scopus+WOS(Set {inicio+1}-{fin}).txt", texto_lote)
            inicio = fin
    st.session_state["parte4_zip_bytes"] = zip_buffer.getvalue()

    st.session_state["parte4_generada"] = True
    st.session_state["parte4_en_proceso"] = False
    st.rerun()

# 🔹 FASE 3 – Mostrar mensajes cuando la generación ha terminado
if st.session_state["parte4_generada"]:
    with col1:
        st.markdown(
            "<div style='font-size: 4rem; text-align: center; margin-top: 1rem; margin-bottom: 1rem;'>🔚</div>",
            unsafe_allow_html=True
        )
        st.success("✅ Final files have been successfully generated.")
        st.info("🔁 Use 'Reset All' to start a new process.")

         # 📌 Enfoque más orientado a citación
        st.warning("📌 Please cite the Article that documents this Application:")

        st.text_area(
            "Citation (APA 7):",
            "Diez-Junguitu, D. & Peña-Cerezo, M. Á. (2026). "
            "BiblioMerge: A Python-based automated tool to merge WoS and Scopus bibliographic data, "
            "compatible with Biblioshiny, BibExcel, VOSviewer, SciMAT, and ScientoPy. "
            "Journal of Informetrics, 20 (1), 1-21, 101770. https://doi.org/10.1016/j.joi.2026.101770",
            height=110
)
        st.link_button(
            "🧾 Open Article",
            "https://doi.org/10.1016/j.joi.2026.101770"
        )

# ----------- DESCARGABLES, REPORTING E HISTOGRAMAS - (muestra mientras parte4_generada == True) -----------

with col2:
    
   if st.session_state.get("parte4_generada"):

        df_final = st.session_state.get("df_final")  
        if all(
            key in st.session_state for key in [
                "parte4_excel_bytes",
                "parte4_csv_bytes",
                "parte4_ris_bytes",
                "parte4_txt_bytes",
                "parte4_zip_bytes"
            ]
        ):
            st.markdown("---")
            st.markdown("### 📥 Exported files summary")
    
            st.markdown("""
                <style>
                .striped {
                    background-color: #f5f5f5;
                    padding: 0.5em;
                    border-radius: 0.25em;
                }
                .normal {
                    padding: 0.5em;
                }
                </style>
            """, unsafe_allow_html=True)
    
            col1, col2, col3 = st.columns([1.5, 1.5, 2])
            with col1: st.markdown("**📁 Download**")
            with col2: st.markdown("**📄 Structure**")
            with col3: st.markdown("**🔗 Compatible with**")
    
            # Fila 1
            col1, col2, col3 = st.columns([1.5, 1.5, 2])
            with col1:
                st.download_button("📥 Excel", st.session_state["parte4_excel_bytes"], "Final Scopus+WOS.xlsx", key="dl_xlsx")
            with col2: st.markdown('<div class="normal">Scopus</div>', unsafe_allow_html=True)
            with col3: st.markdown('<div class="normal">Manual use / Excel</div>', unsafe_allow_html=True)
    
            # Fila 2
            col1, col2, col3 = st.columns([1.5, 1.5, 2])
            with col1:
                st.download_button("📥 CSV", st.session_state["parte4_csv_bytes"], "Final Scopus+WOS.csv", key="dl_csv")
            with col2: st.markdown('<div class="striped">Scopus</div>', unsafe_allow_html=True)
            with col3: st.markdown('<div class="striped">Biblioshiny, VOSviewer, ScientoPy</div>', unsafe_allow_html=True)
    
            # Fila 3
            col1, col2, col3 = st.columns([1.5, 1.5, 2])
            with col1:
                st.download_button("📥 RIS", st.session_state["parte4_ris_bytes"], "Final Scopus+WOS.ris", key="dl_ris")
            with col2: st.markdown('<div class="normal">Scopus</div>', unsafe_allow_html=True)
            with col3: st.markdown('<div class="normal">SciMAT, BibExcel</div>', unsafe_allow_html=True)
    
            # Fila 4
            col1, col2, col3 = st.columns([1.5, 1.5, 2])
            with col1:
                st.download_button("📥 Full TXT", st.session_state["parte4_txt_bytes"], "Final Scopus+WOS.txt", key="dl_txt")
            with col2: st.markdown('<div class="striped">WoS</div>', unsafe_allow_html=True)
            with col3: st.markdown('<div class="striped">SciMAT</div>', unsafe_allow_html=True)
    
            # Fila 5
            col1, col2, col3 = st.columns([1.5, 1.5, 2])
            with col1:
                st.download_button("📥 Batch TXT (ZIP)", st.session_state["parte4_zip_bytes"], "Final Scopus+WOS_lotes.zip", key="dl_zip")
            with col2: st.markdown('<div class="normal">WoS (500 records per file)</div>', unsafe_allow_html=True)
            with col3: st.markdown('<div class="normal">BibExcel</div>', unsafe_allow_html=True)
                
            st.markdown("---")
        
            def mostrar_top(df, columna, titulo, color, max_label_length=40):
                top_vals = (
                    df[columna]
                    .str.split(';')
                    .explode()
                    .str.strip()
                    .dropna()
                )
                top_vals = top_vals[top_vals != '']  # Eliminar vacíos
                top_vals = top_vals.value_counts().head(25)
            
                # Recortar etiquetas largas
                etiquetas_recortadas = [
                    val if len(val) <= max_label_length else val[:max_label_length] + '...'
                    for val in top_vals.index
                ]
            
                fig, ax = plt.subplots(figsize=(8, 4))
                ax.bar(etiquetas_recortadas, top_vals.values, color=color)
                ax.set_title(titulo)
                plt.xticks(rotation=90)
                st.pyplot(fig)
        
            st.markdown("### 📊 Final Summary Report")
            st.write(f"**Final Records:** {df_final.shape[0]}")
        
            # Contar elementos únicos en cada campo
           
            autores_limpios = (
                df_final["Authors"]
                .dropna()
                .str.split(";")
                .explode()
                .str.strip()
            )

            num_autores = autores_limpios.nunique()

            # 🔍 Limpieza y conteo exacto de Author Keywords
            author_keywords_limpios = (
                df_final["Author Keywords"]
                .dropna()
                .str.split(";")
                .explode()
                .str.strip()
            )
            num_author_keywords = author_keywords_limpios.nunique()
            
            # 🔍 Limpieza y conteo exacto de Index Keywords
            index_keywords_limpios = (
                df_final["Index Keywords"]
                .dropna()
                .str.split(";")
                .explode()
                .str.strip()
            )
            num_index_keywords = index_keywords_limpios.nunique()
            
            # 🔍 Limpieza y conteo exacto de Referencias citadas
            references_limpias = (
                df_final["References"]
                .dropna()
                .str.split(";")
                .explode()
                .str.strip()
            )
            num_references = references_limpias.nunique()
            
            st.write(f"**👤 Authors:** {num_autores}")
            st.write(f"**🔑 Author Keywords:** {num_author_keywords}")
            st.write(f"**🏷️ Index Keywords:** {num_index_keywords}")
            st.write(f"**📚 Cited References:** {num_references}")
        
            # Gráficos Top existentes
            mostrar_top(df_final, 'Authors', "👤 Top 25 Authors by articles number", 'green')
            mostrar_top(df_final, 'Author Keywords', "🔑 Top 25 Author Keywords", 'skyblue')
            mostrar_top(df_final, 'Index Keywords', "🏷️ Top 25 Index Keywords", 'salmon')
            mostrar_top(df_final, 'References', "📚 Top 20 Cited References", 'orange')

            
           # 🔚 Limpieza final de outputs generados (Parte 4)
            for key in [
            # Parte 3
                "autores",
                "df_author_keywords",
                "df_index_keywords",
                "df_references_info",
                "output_tablas_bytes",
            
            
            ]:
                if key in st.session_state:
                    del st.session_state[key]
            
            gc.collect()

