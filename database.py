
import json
import os
from pathlib import Path

import firebase_admin
from firebase_admin import credentials, firestore


# CONFIGURAÇÃO DO FIREBASE

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "data" / "database.json"

CAMINHO_CHAVE = Path(os.getenv(
    "FIREBASE_CREDENTIALS",
    str(BASE_DIR / "serviceAccountKey.json")
))

if not CAMINHO_CHAVE.is_absolute():
    CAMINHO_CHAVE = BASE_DIR / CAMINHO_CHAVE

if not firebase_admin._apps:
    if CAMINHO_CHAVE.is_file():
        credencial = credentials.Certificate(str(CAMINHO_CHAVE))
        firebase_admin.initialize_app(credencial)
    else:
        raise RuntimeError(
            "Chave do Firebase não encontrada. "
            "Coloque serviceAccountKey.json na raiz do projeto "
            "ou configure FIREBASE_CREDENTIALS."
        )

db = firestore.client()
COLECAO_USUARIOS = db.collection("usuarios")


# OPERAÇÕES COM USUÁRIOS

def carregar_usuarios():
    usuarios = []

    for documento in COLECAO_USUARIOS.stream():
        usuario = documento.to_dict() or {}

        if "id" not in usuario:
            try:
                usuario["id"] = int(documento.id)
            except ValueError:
                continue

        usuarios.append(usuario)

    return sorted(usuarios, key=lambda u: int(u.get("id", 0)))


def salvar_usuarios(usuarios):
    # Atualiza os documentos recebidos sem excluir os demais.
    for inicio in range(0, len(usuarios), 400):
        lote = db.batch()

        for usuario in usuarios[inicio:inicio + 400]:
            documento_id = str(int(usuario["id"]))
            referencia = COLECAO_USUARIOS.document(documento_id)
            lote.set(referencia, usuario)

        lote.commit()


def buscar_id(user_id, incluir_inativos=False):
    if user_id is None:
        return None

    try:
        documento = COLECAO_USUARIOS.document(str(int(user_id))).get()
    except (TypeError, ValueError):
        return None

    if not documento.exists:
        return None

    usuario = documento.to_dict() or {}
    usuario.setdefault("id", int(documento.id))

    if not incluir_inativos and usuario.get("excluido", False):
        return None

    return usuario


def buscar_email(email, ignorar_id=None):
    email = email.strip().lower()
    id_ignorado = int(ignorar_id or -1)

    for usuario in carregar_usuarios():
        email_usuario = usuario.get("email", "").strip().lower()

        if email_usuario == email and int(usuario.get("id", 0)) != id_ignorado:
            return usuario

    return None


def proximo_id(usuarios):
    return max(
        (int(usuario.get("id", 0)) for usuario in usuarios),
        default=0
    ) + 1


# MIGRAÇÃO DO JSON PARA O FIRESTORE

def migrar_json_para_firestore():
    if next(COLECAO_USUARIOS.limit(1).stream(), None) is not None:
        print("Firestore já contém usuários; migração ignorada.")
        return

    if not DATABASE.exists():
        print("database.json não encontrado.")
        return

    with DATABASE.open(encoding="utf-8") as arquivo:
        usuarios = json.load(arquivo)

    if not isinstance(usuarios, list):
        raise ValueError("database.json precisa conter uma lista de usuários.")

    if not usuarios:
        print("database.json está vazio.")
        return

    salvar_usuarios(usuarios)
    print(f"Migração concluída: {len(usuarios)} usuário(s) transferido(s).")
