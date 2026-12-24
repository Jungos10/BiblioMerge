"""Enriquecimiento de identificadores WoS para BiblioMerge.

Adaptado de WoSNames.ipynb, bloques 4–28 (David Diez Junguitu).
Entrada: DataFrame WoS original con AU y AF; UT, RI y OI opcionales.
Salida: copia con Author(s) ID, alineado por posición con AU y AF.
No modifica el DataFrame original ni fusiona Scopus con WoS.

Dependencias: pandas, Python 3.9+.
La coincidencia intradocumento y la validación formal de un ID no
constituyen una verificación externa de la identidad de su titular.
"""
import re
import unicodedata
from collections import defaultdict, Counter
from itertools import product

import pandas as pd

def normalizar_nombre(nombre):

    nombre = str(nombre).strip()

    # 1. Intentar corregir problemas de codificación
    if any(c in nombre for c in ['Ã', 'Â', 'â']):
        try:
            nombre = nombre.encode('latin1').decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass

    # 2. Convertir a minúsculas
    nombre = nombre.casefold()

    # 3. Eliminar títulos académicos
    nombre = re.sub(
        r'\b(?:dr|prof|phd)\b\.?',
        '',
        nombre
    )

    # 4. Eliminar diacríticos
    nombre = unicodedata.normalize('NFKD', nombre)

    nombre = ''.join(
        c for c in nombre
        if not unicodedata.combining(c)
    )

    # 5. Sustituir signos de puntuación por espacios
    nombre = re.sub(r'[^\w\s]', ' ', nombre)

    # 6. Eliminar espacios redundantes
    nombre = re.sub(r'\s+', ' ', nombre).strip()

    return nombre


def normalizar_nombre_compacto(nombre):

    nombre = normalizar_nombre(nombre)

    return nombre.replace(' ', '')


def coincidencia_omision_iniciales(nombre1, nombre2):

    tokens1 = normalizar_nombre(nombre1).split()
    tokens2 = normalizar_nombre(nombre2).split()

    # Identificar el nombre más corto y el más largo

    if len(tokens1) <= len(tokens2):
        corto, largo = tokens1, tokens2
    else:
        corto, largo = tokens2, tokens1

    # Debe existir una diferencia de longitud

    if len(corto) == len(largo):
        return False

    # Exigir al menos dos componentes completos

    if sum(len(t) > 1 for t in corto) < 2:
        return False

    # Comprobar que los componentes coinciden en orden
    # y que solo se omiten iniciales

    i = 0

    for token in largo:

        if i < len(corto) and token == corto[i]:
            i += 1

        elif len(token) != 1:
            return False

    return i == len(corto)


def coincidencia_expansion_iniciales(nombre1, nombre2):

    # Exigir una separación explícita entre
    # apellidos y nombres de pila

    if ',' not in nombre1 or ',' not in nombre2:
        return False

    apellido1, nombres1 = nombre1.split(',', 1)
    apellido2, nombres2 = nombre2.split(',', 1)

    apellido1 = normalizar_nombre_compacto(apellido1)
    apellido2 = normalizar_nombre_compacto(apellido2)

    # Los apellidos deben coincidir

    if not apellido1 or apellido1 != apellido2:
        return False

    tokens1 = normalizar_nombre(nombres1).split()
    tokens2 = normalizar_nombre(nombres2).split()

    # Exigir el mismo número de componentes

    if not tokens1 or len(tokens1) != len(tokens2):
        return False

    nombre_completo_comun = False
    expansion_detectada = False

    for t1, t2 in zip(tokens1, tokens2):

        # Componentes idénticos

        if t1 == t2:

            if len(t1) > 1:
                nombre_completo_comun = True

            continue

        # Inicial en el primer nombre

        if len(t1) == 1 and len(t2) > 1:

            if t1 == t2[0]:
                expansion_detectada = True
                continue

        # Inicial en el segundo nombre

        if len(t2) == 1 and len(t1) > 1:

            if t2 == t1[0]:
                expansion_detectada = True
                continue

        # Componente contradictorio

        return False

    return (
        nombre_completo_comun
        and expansion_detectada
    )


def coincidencia_omision_nombres(nombre1, nombre2):

    if ',' not in nombre1 or ',' not in nombre2:
        return False

    apellido1, nombres1 = nombre1.split(',', 1)
    apellido2, nombres2 = nombre2.split(',', 1)

    apellido1 = normalizar_nombre_compacto(apellido1)
    apellido2 = normalizar_nombre_compacto(apellido2)

    # Exigir coincidencia de apellidos

    if not apellido1 or apellido1 != apellido2:
        return False

    tokens1 = normalizar_nombre(nombres1).split()
    tokens2 = normalizar_nombre(nombres2).split()

    # Identificar el nombre más corto y el más largo

    if len(tokens1) <= len(tokens2):
        corto, largo = tokens1, tokens2
    else:
        corto, largo = tokens2, tokens1

    if not corto or len(corto) == len(largo):
        return False

    # Exigir al menos un nombre completo común

    if not any(len(t) > 1 for t in corto):
        return False

    # Comprobar coincidencia ordenada de componentes

    i = 0
    omitidos = []

    for token in largo:

        if i < len(corto) and token == corto[i]:
            i += 1
        else:
            omitidos.append(token)

    if i != len(corto):
        return False

    # Debe haberse omitido al menos un nombre completo

    return any(len(t) > 1 for t in omitidos)


def coincidencia_iniciales_completas(nombre1, nombre2):

    if ',' not in nombre1 or ',' not in nombre2:
        return False

    apellido1, nombres1 = nombre1.split(',', 1)
    apellido2, nombres2 = nombre2.split(',', 1)

    apellido1 = normalizar_nombre_compacto(apellido1)
    apellido2 = normalizar_nombre_compacto(apellido2)

    # Exigir coincidencia de apellidos

    if not apellido1 or apellido1 != apellido2:
        return False

    tokens1 = normalizar_nombre(nombres1).split()
    tokens2 = normalizar_nombre(nombres2).split()

    if not tokens1 or len(tokens1) != len(tokens2):
        return False

    # Un nombre debe contener exclusivamente iniciales
    # y el otro exclusivamente nombres completos

    caso1 = (
        all(len(t) == 1 for t in tokens1)
        and all(len(t) > 1 for t in tokens2)
    )

    caso2 = (
        all(len(t) == 1 for t in tokens2)
        and all(len(t) > 1 for t in tokens1)
    )

    if not (caso1 or caso2):
        return False

    # Comparar las iniciales en el mismo orden

    iniciales1 = [t[0] for t in tokens1]
    iniciales2 = [t[0] for t in tokens2]

    return iniciales1 == iniciales2


def coincidencia_omision_apellidos(nombre1, nombre2):

    if ',' not in nombre1 or ',' not in nombre2:
        return False

    apellido1, nombres1 = nombre1.split(',', 1)
    apellido2, nombres2 = nombre2.split(',', 1)

    ap1 = normalizar_nombre(apellido1).split()
    ap2 = normalizar_nombre(apellido2).split()

    if not ap1 or not ap2:
        return False

    # Identificar el apellido corto y el largo

    if len(ap1) <= len(ap2):
        corto, largo = ap1, ap2
    else:
        corto, largo = ap2, ap1

    # Debe existir una omisión de componentes

    if len(corto) == len(largo):
        return False

    # Comprobar que el apellido corto está contenido
    # de forma consecutiva en el apellido largo

    apellido_compatible = any(
        largo[i:i + len(corto)] == corto
        for i in range(len(largo) - len(corto) + 1)
    )

    if not apellido_compatible:
        return False

    # Comparar los nombres de pila

    tokens1 = normalizar_nombre(nombres1).split()
    tokens2 = normalizar_nombre(nombres2).split()

    if not tokens1 or len(tokens1) != len(tokens2):
        return False

    nombre_completo_comun = False

    for t1, t2 in zip(tokens1, tokens2):

        if t1 == t2:

            if len(t1) > 1:
                nombre_completo_comun = True

            continue

        # Expansión compatible de iniciales

        if len(t1) == 1 and len(t2) > 1:

            if t1 == t2[0]:
                continue

        if len(t2) == 1 and len(t1) > 1:

            if t2 == t1[0]:
                continue

        return False

    return nombre_completo_comun


def coincidencia_iniciales_concatenadas(nombre1, nombre2):

    if ',' not in nombre1 or ',' not in nombre2:
        return False

    apellido1, nombres1 = nombre1.split(',', 1)
    apellido2, nombres2 = nombre2.split(',', 1)

    apellido1 = normalizar_nombre_compacto(apellido1)
    apellido2 = normalizar_nombre_compacto(apellido2)

    # Exigir coincidencia de apellidos

    if not apellido1 or apellido1 != apellido2:
        return False

    tokens1 = normalizar_nombre(nombres1).split()
    tokens2 = normalizar_nombre(nombres2).split()

    def comprobar(concatenado, completos):

        # Un único componente con varias iniciales

        if len(concatenado) != 1:
            return False

        iniciales = concatenado[0]

        if not iniciales.isalpha():
            return False

        # Exigir entre 2 y 5 iniciales

        if not 2 <= len(iniciales) <= 5:
            return False

        # El número de iniciales debe coincidir
        # con el número de nombres completos

        if len(iniciales) != len(completos):
            return False

        if not all(
            len(t) > 1 and t.isalpha()
            for t in completos
        ):
            return False

        iniciales_esperadas = ''.join(
            t[0] for t in completos
        )

        return iniciales == iniciales_esperadas

    return (
        comprobar(tokens1, tokens2)
        or comprobar(tokens2, tokens1)
    )


def evaluar_todas_reglas(nombre1, nombre2):

    reglas = []

    # R1 - Coincidencia exacta

    if nombre1.strip() == nombre2.strip():
        reglas.append('R1')

    n1 = normalizar_nombre(nombre1)
    n2 = normalizar_nombre(nombre2)

    if not n1 or not n2:
        return reglas

    # R2 - Coincidencia normalizada

    if n1 == n2:
        reglas.append('R2')

    # R3 - Componentes reordenados

    if sorted(n1.split()) == sorted(n2.split()):
        reglas.append('R3')

    # R4 - Sin separadores

    if (
        normalizar_nombre_compacto(nombre1)
        ==
        normalizar_nombre_compacto(nombre2)
    ):
        reglas.append('R4')

    # R5 - Omisión de iniciales

    if coincidencia_omision_iniciales(nombre1, nombre2):
        reglas.append('R5')

    # R6 - Expansión de iniciales

    if coincidencia_expansion_iniciales(nombre1, nombre2):
        reglas.append('R6')

    # R7 - Omisión de nombres completos

    if coincidencia_omision_nombres(nombre1, nombre2):
        reglas.append('R7')

    # R8 - Iniciales completas

    if coincidencia_iniciales_completas(nombre1, nombre2):
        reglas.append('R8')

    # R9 - Omisión de apellidos

    if coincidencia_omision_apellidos(nombre1, nombre2):
        reglas.append('R9')

    # R10 - Iniciales concatenadas

    if coincidencia_iniciales_concatenadas(nombre1, nombre2):
        reglas.append('R10')

    return reglas


def validar_researcherid(identificador):

    identificador = str(identificador).strip().upper()

    patron = r'[A-Z]+-[0-9]{4}-[0-9]{4}'

    return bool(re.fullmatch(patron, identificador))


def validar_orcid(identificador):

    identificador = str(identificador).strip().upper()

    # Comprobar estructura

    patron = r'[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]'

    if not re.fullmatch(patron, identificador):
        return False

    # Eliminar guiones

    codigo = identificador.replace('-', '')

    # Calcular dígito de control

    total = 0

    for digito in codigo[:-1]:
        total = (total + int(digito)) * 2

    resto = total % 11

    resultado = (12 - resto) % 11

    digito_control = 'X' if resultado == 10 else str(resultado)

    return codigo[-1] == digito_control


def asignar_identificador(ids_mayor, ids_menor):

    mayor = set(ids_mayor)
    menor = set(ids_menor)

    todos = mayor | menor

    # Sin identificadores candidatos

    if not todos:
        return '', 'Sin candidato'

    # Varios identificadores distintos

    if len(todos) > 1:
        return '', 'Conflicto'

    # Un único identificador de mayor confianza

    if len(mayor) == 1:
        return next(iter(mayor)), 'Asignado'

    # Identificador de menor confianza

    return '', 'Pendiente de corroboracion'


# Identificadores y niveles de confianza definitivos (bloque 22).
REGLAS = {
    'R1': 'R1 - Exacta',
    'R2': 'R2 - Normalizada',
    'R3': 'R3 - Reordenada',
    'R4': 'R4 - Sin separadores',
    'R5': 'R5 - Omision de iniciales',
    'R6': 'R6 - Expansion de iniciales',
    'R7': 'R7 - Omision de nombres completos',
    'R8': 'R8 - Iniciales completas',
    'R9': 'R9 - Omision de apellidos',
    'R10': 'R10 - Iniciales concatenadas',
}
MAYOR_CONFIANZA = frozenset(('R1', 'R2', 'R3', 'R4', 'R5', 'R6'))
CAMPO_ID = 'Author(s) ID'


def _texto(valor):
    return '' if pd.isna(valor) else str(valor)


def _posiciones(valor):
    texto = _texto(valor)
    if not texto.strip():
        return []
    return [parte.strip() for parte in texto.split(';')]


def _entradas_identificadores(texto):
    """Genera entradas sin perder los problemas de extracción."""
    for elemento in _texto(texto).split(';'):
        elemento = elemento.strip()
        if not elemento:
            continue
        if '/' not in elemento:
            yield elemento, '', '', 'Sin separador /'
            continue
        nombre, identificador = (v.strip() for v in elemento.rsplit('/', 1))
        if not nombre or not identificador:
            motivo = 'Identificador sin nombre' if not nombre else 'Nombre sin identificador'
            yield elemento, nombre, identificador.upper(), motivo
        else:
            yield elemento, nombre, identificador.upper(), ''


def _generar_id_operativo(ri, oi, diccionario_RI_OI):
    if ri and oi:
        if diccionario_RI_OI.get(ri) == oi:
            return 'ORCID:' + oi, 'Equivalencia RI-OI'
        return '', 'Equivalencia pendiente de revision'
    if ri:
        if ri in diccionario_RI_OI:
            return 'ORCID:' + diccionario_RI_OI[ri], 'RI convertido a ORCID'
        return 'WOS:' + ri, 'ResearcherID original'
    if oi:
        return 'ORCID:' + oi, 'ORCID original'
    return '', 'Sin identificador asignado'


def enriquecer_autores_wos(dfwos, *, devolver_auditoria=False):
    """Enriquece un DataFrame WoS, sin modificar los campos originales.

    Uso:
        dfwos_enriquecido = enriquecer_autores_wos(dfwos)
        dfwos_enriquecido, auditoria = enriquecer_autores_wos(
            dfwos, devolver_auditoria=True)

    AU y AF deben existir y tener el mismo número de posiciones por documento.
    Si hay desalineación o un hueco en los nombres, se detiene el proceso para
    no desplazar identificadores. RI y OI pueden faltar completamente.
    No se proporcionan identificadores a partir de coincidencias de nombres
    entre documentos. Las equivalencias RI/OI se obtienen exclusivamente a
    partir de identificadores candidatos del corpus.

    La auditoría opcional contiene:
        resumen: dict con recuentos.
        apariciones: DataFrame, una fila por posición de autor.
        emparejamientos: DataFrame, candidatos inequívocos por regla.
        incidencias: DataFrame, entradas rechazadas o ambiguas.
        equivalencias: DataFrame, parejas RI/OI aceptadas.
        parejas_candidatas: DataFrame, parejas RI/OI observadas.
    El campo Indice es la posición entera de fila en el DataFrame de entrada,
    mientras Indice_original conserva su etiqueta, incluso si no es única.
    """
    if not isinstance(dfwos, pd.DataFrame):
        raise TypeError('dfwos debe ser un pandas.DataFrame')
    if not dfwos.columns.is_unique:
        raise ValueError('El DataFrame contiene columnas duplicadas')
    faltan = {'AU', 'AF'} - set(dfwos.columns)
    if faltan:
        raise ValueError('Faltan campos WoS: ' + ', '.join(sorted(faltan)))
    if CAMPO_ID in dfwos.columns:
        raise ValueError(f'El campo {CAMPO_ID} ya existe; use el DataFrame WoS original.')

    originales = dfwos.copy(deep=True)
    apariciones = []
    coincidencias = []
    incidencias = []
    por_documento = []
    extraidos = Counter()
    duplicados = 0

    # Emparejamiento exclusivamente dentro del documento de origen.
    for indice, (indice_original, fila) in enumerate(dfwos.iterrows()):
        au = _posiciones(fila['AU'])
        af = _posiciones(fila['AF'])
        ut = _texto(fila.get('UT', ''))
        contexto = {'Indice': indice, 'Indice_original': indice_original,
                    'WoS Document ID': ut}
        if len(au) != len(af) or not all(au) or not all(af):
            raise ValueError(
                f'Desalineacion AU/AF o nombres vacios en documento '
                f'{indice} ({ut}): AU={len(au)}, AF={len(af)}.'
            )

        filas_doc = []
        for pos, (nombre_au, nombre_af) in enumerate(zip(au, af)):
            filas_doc.append({
                **contexto, 'Posicion AF': pos, 'Author': nombre_au,
                'Author full name': nombre_af,
                'RI_Mayor': set(), 'RI_Menor': set(),
                'OI_Mayor': set(), 'OI_Menor': set(),
            })

        vistas = set()
        posiciones_por_id = defaultdict(set)
        ids_ambiguos = set()

        for tipo, validador in (('RI', validar_researcherid), ('OI', validar_orcid)):
            for entrada, nombre, id_, motivo in _entradas_identificadores(fila.get(tipo, '')):
                datos = {**contexto, 'Tipo ID': tipo, 'Identificador': id_,
                         'Nombre RI/OI': nombre, 'Entrada original': entrada}
                if motivo:
                    incidencias.append({**datos, 'Motivo': motivo})
                    continue
                extraidos[tipo] += 1
                clave = (tipo, nombre, id_)
                if clave in vistas:
                    duplicados += 1
                    continue
                vistas.add(clave)
                if not validador(id_):
                    incidencias.append({**datos, 'Motivo': 'ID invalido'})
                    continue

                # Se evalúan las diez reglas para TODAS las posiciones.
                # Una regla mejor no permite ignorar otro autor compatible.
                candidatos = []
                for pos, nombre_af in enumerate(af):
                    if not nombre or not normalizar_nombre(nombre_af):
                        continue
                    reglas = evaluar_todas_reglas(nombre_af, nombre)
                    if reglas:
                        candidatos.append((pos, reglas[0], reglas))

                if not candidatos:
                    incidencias.append({**datos, 'Motivo': 'Sin coincidencia'})
                    continue

                clave_id = (tipo, id_)
                posiciones_por_id[clave_id].update(pos for pos, _, _ in candidatos)

                if len(candidatos) != 1:
                    ids_ambiguos.add(clave_id)
                    incidencias.append({**datos, 'Motivo': 'Candidatos competidores',
                                        'Posiciones candidatas': [p for p, _, _ in candidatos],
                                        'Reglas candidatas': [r for _, _, r in candidatos]})
                    # Retener como evidencia débil para el control de conflictos.
                    for pos, _, _ in candidatos:
                        filas_doc[pos][f'{tipo}_Menor'].add(id_)
                    continue

                pos, regla, _ = candidatos[0]
                confianza = 'Mayor' if regla in MAYOR_CONFIANZA else 'Menor'
                filas_doc[pos][f'{tipo}_{confianza}'].add(id_)
                coincidencias.append({
                    **datos, 'Posicion AF': pos, 'Nombre AF': af[pos],
                    'Regla consolidada': REGLAS[regla],
                    'Nivel de confianza': confianza,
                })

        # El mismo identificador no debe haber sido vinculado a coautores
        # diferentes, ni siquiera si cada entrada aislada parecía única.
        for (tipo, id_), posiciones in posiciones_por_id.items():
            if len(posiciones) > 1:
                ids_ambiguos.add((tipo, id_))
                incidencias.append({**contexto, 'Tipo ID': tipo,
                                    'Identificador': id_,
                                    'Motivo': 'ID en varias posiciones del documento',
                                    'Posiciones candidatas': sorted(posiciones)})
        for dato in filas_doc:
            for tipo in ('RI', 'OI'):
                mayor, menor = dato[f'{tipo}_Mayor'], dato[f'{tipo}_Menor']
                id_, estado = asignar_identificador(mayor, menor)
                if any((tipo, candidato) in ids_ambiguos for candidato in mayor | menor):
                    id_, estado = '', 'Conflicto intradocumento'
                dato[f'{tipo}_Mayor'] = sorted(mayor)
                dato[f'{tipo}_Menor'] = sorted(menor)
                dato[f'{tipo}_Asignado'] = id_
                dato[f'Estado_{tipo}'] = estado
        por_documento.append(filas_doc)
        apariciones.extend(filas_doc)

    # Equivalencias globales, pero nunca mediante el nombre del autor.
    # Todas las parejas candidatas (incluidas las débiles) pueden refutar
    # una equivalencia; solo las parejas coasignadas pueden establecerla.
    todas_parejas = set()
    parejas_asignadas = set()
    for dato in apariciones:
        ri = set(dato['RI_Mayor']) | set(dato['RI_Menor'])
        oi = set(dato['OI_Mayor']) | set(dato['OI_Menor'])
        todas_parejas.update(product(ri, oi))
        if dato['RI_Asignado'] and dato['OI_Asignado']:
            parejas_asignadas.add((dato['RI_Asignado'], dato['OI_Asignado']))

    ri_a_oi, oi_a_ri = defaultdict(set), defaultdict(set)
    for ri, oi in todas_parejas:
        ri_a_oi[ri].add(oi)
        oi_a_ri[oi].add(ri)
    equivalencias = sorted((ri, oi) for ri, oi in parejas_asignadas
                          if len(ri_a_oi[ri]) == 1 and len(oi_a_ri[oi]) == 1)
    diccionario_RI_OI = dict(equivalencias)
    assert len(diccionario_RI_OI) == len(equivalencias) == len({oi for _, oi in equivalencias})

    ids_documento = []
    for filas_doc in por_documento:
        for dato in filas_doc:
            id_, origen = _generar_id_operativo(
                dato['RI_Asignado'], dato['OI_Asignado'], diccionario_RI_OI)
            dato['ID_Operativo'] = id_
            dato['Origen_ID_Operativo'] = origen

        # No publicar colisiones tras convertir RI a ORCID.
        contador = Counter(d['ID_Operativo'] for d in filas_doc if d['ID_Operativo'])
        for dato in filas_doc:
            id_ = dato['ID_Operativo']
            if id_ and contador[id_] > 1:
                incidencias.append({
                    'Indice': dato['Indice'], 'Indice_original': dato['Indice_original'],
                    'WoS Document ID': dato['WoS Document ID'], 'Identificador': id_,
                    'Posicion AF': dato['Posicion AF'], 'Motivo': 'Colision ID operativo'
                })
                dato['ID_Operativo'] = ''
                dato['Origen_ID_Operativo'] = 'Colision intradocumento'

        ids = [dato['ID_Operativo'] for dato in filas_doc]
        cadena = '; '.join(ids)
        if ids and [v.strip() for v in cadena.split(';')] != ids:
            raise RuntimeError('Error de reconstruccion posicional de Author(s) ID')
        ids_documento.append(cadena)

    enriquecido = originales.copy(deep=True)
    enriquecido[CAMPO_ID] = ids_documento
    if not enriquecido[originales.columns].equals(originales):
        raise RuntimeError('Se han modificado los campos originales')
    if not devolver_auditoria:
        return enriquecido

    resumen = {
        'Documentos originales': len(dfwos),
        'Documentos enriquecidos': len(enriquecido),
        'Apariciones de autores': len(apariciones),
        'Entradas RI extraidas': extraidos['RI'],
        'Entradas OI extraidas': extraidos['OI'],
        'Duplicidades exactas eliminadas': duplicados,
        'Coincidencias de mayor confianza': sum(c['Nivel de confianza'] == 'Mayor' for c in coincidencias),
        'Coincidencias de menor confianza': sum(c['Nivel de confianza'] == 'Menor' for c in coincidencias),
        'Equivalencias RI-OI': len(equivalencias),
        'Identificadores operativos': sum(bool(d['ID_Operativo']) for d in apariciones),
        'Incidencias registradas': len(incidencias),
        'Errores de longitud': 0,
        'Errores de posicion': 0,
        'Campos originales intactos': True,
    }
    columnas_ap = ['Indice', 'Indice_original', 'WoS Document ID', 'Posicion AF',
                   'Author', 'Author full name', 'RI_Mayor', 'RI_Menor',
                   'OI_Mayor', 'OI_Menor', 'RI_Asignado', 'Estado_RI',
                   'OI_Asignado', 'Estado_OI', 'ID_Operativo', 'Origen_ID_Operativo']
    columnas_co = ['Indice', 'Indice_original', 'WoS Document ID', 'Tipo ID',
                   'Identificador', 'Nombre RI/OI', 'Entrada original',
                   'Posicion AF', 'Nombre AF', 'Regla consolidada', 'Nivel de confianza']
    columnas_in = ['Indice', 'Indice_original', 'WoS Document ID', 'Tipo ID',
                   'Identificador', 'Nombre RI/OI', 'Entrada original', 'Motivo',
                   'Posicion AF', 'Posiciones candidatas', 'Reglas candidatas']
    auditoria = {
        'resumen': resumen,
        'apariciones': pd.DataFrame(apariciones, columns=columnas_ap),
        'emparejamientos': pd.DataFrame(coincidencias, columns=columnas_co),
        'incidencias': pd.DataFrame(incidencias, columns=columnas_in),
        'equivalencias': pd.DataFrame(equivalencias, columns=['RI_Asignado', 'OI_Asignado']),
        'parejas_candidatas': pd.DataFrame(sorted(todas_parejas), columns=['RI', 'OI']),
    }
    return enriquecido, auditoria
