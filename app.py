import json
import os
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
import firebase_admin
from firebase_admin import credentials, firestore
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "data" / "database.json"
UPLOADS = BASE_DIR / "static" / "uploads"
AVATAR = "static/images/default_avatar.png"
EXTENSOES_PERMITIDAS = {"png", "jpg", "jpeg", "webp"}

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY"),
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "0") == "1",
    WTF_CSRF_TIME_LIMIT=3600,
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
)

if not app.config["SECRET_KEY"]:
    raise RuntimeError("Configure SECRET_KEY no arquivo .env.")

csrf = CSRFProtect(app)


# FIREBASE / CLOUD FIRESTORE ------------------------------------------

# A chave fica fora do GitHub. No Codespaces, deixe serviceAccountKey.json
# na raiz do projeto ou informe outro caminho em FIREBASE_CREDENTIALS.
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
            "Chave do Firebase não encontrada. Coloque serviceAccountKey.json "
            "na raiz do projeto ou configure FIREBASE_CREDENTIALS."
        )

db = firestore.client()
COLECAO_USUARIOS = db.collection("usuarios")


# BANCO DE DADOS ------------------------------------------------------

def carregar_usuarios():
    """Carrega todos os usuários da coleção usuarios do Firestore."""
    usuarios = []
    for documento in COLECAO_USUARIOS.stream():
        usuario = documento.to_dict() or {}
        # Mantém o ID numérico que o restante do sistema já utiliza.
        if "id" not in usuario:
            try:
                usuario["id"] = int(documento.id)
            except ValueError:
                continue
        usuarios.append(usuario)

    return sorted(usuarios, key=lambda u: int(u.get("id", 0)))


def salvar_usuarios(usuarios):
    """
    Sincroniza a lista recebida com a coleção do Firestore.
    Os IDs numéricos existentes são usados como IDs dos documentos.
    """
    ids_presentes = {str(int(usuario["id"])) for usuario in usuarios}

    operacoes = []
    for usuario in usuarios:
        documento_id = str(int(usuario["id"]))
        operacoes.append(("set", documento_id, usuario))

    # Mantém o comportamento anterior de salvar a lista completa.
    for documento in COLECAO_USUARIOS.stream():
        if documento.id not in ids_presentes:
            operacoes.append(("delete", documento.id, None))

    # Divide em lotes para respeitar o limite de operações por batch.
    for inicio in range(0, len(operacoes), 400):
        lote = db.batch()
        for tipo, documento_id, dados in operacoes[inicio:inicio + 400]:
            referencia = COLECAO_USUARIOS.document(documento_id)
            if tipo == "set":
                lote.set(referencia, dados)
            else:
                lote.delete(referencia)
        lote.commit()


def migrar_json_para_firestore():
    """
    Importa o database.json apenas quando a coleção usuarios está vazia.
    O JSON permanece intacto como cópia de segurança.
    """
    if next(COLECAO_USUARIOS.limit(1).stream(), None) is not None:
        print("Firestore já contém usuários; migração automática ignorada.")
        return

    if not DATABASE.exists():
        print("database.json não encontrado; nenhuma migração necessária.")
        return

    with DATABASE.open(encoding="utf-8") as arquivo:
        usuarios_json = json.load(arquivo)

    if not isinstance(usuarios_json, list):
        raise ValueError("database.json precisa conter uma lista de usuários.")

    if not usuarios_json:
        print("database.json está vazio; não há usuários para migrar.")
        return

    # Preserva os campos e tipos originais, inclusive id numérico e booleanos.
    salvar_usuarios(usuarios_json)
    print(f"Migração concluída: {len(usuarios_json)} usuário(s) transferido(s).")


def proximo_id(usuarios):
    return max((int(u.get("id", 0)) for u in usuarios), default=0) + 1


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
    return next(
        (
            usuario for usuario in carregar_usuarios()
            if usuario.get("email", "").strip().lower() == email
            and int(usuario.get("id", 0)) != int(ignorar_id or -1)
        ),
        None,
    )


def usuario_publico(usuario):
    if not usuario:
        return None
    return {chave: valor for chave, valor in usuario.items() if chave != "senha_hash"}


def usuario_atual():
    user_id = session.get("user_id")
    usuario = buscar_id(user_id) if user_id is not None else None
    if user_id is not None and usuario is None:
        session.clear()
    return usuario


def criar_administrador_inicial():
    email = os.getenv("ADMIN_EMAIL", "").strip().lower()
    senha = os.getenv("ADMIN_PASSWORD", "")
    if not email or not senha:
        return

    usuarios = carregar_usuarios()
    if any(u.get("funcao") == "admin" for u in usuarios):
        return
    if buscar_email(email):
        return

    usuarios.append({
        "id": proximo_id(usuarios),
        "nome": os.getenv("ADMIN_NAME", "Administrador"),
        "email": email,
        "senha_hash": generate_password_hash(senha, method="pbkdf2:sha256"),
        "foto_perfil": AVATAR,
        "data_cadastro": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "funcao": "admin",
        "excluido": False,
    })
    salvar_usuarios(usuarios)


UPLOADS.mkdir(parents=True, exist_ok=True)
migrar_json_para_firestore()
criar_administrador_inicial()


# AUTENTICAÇÃO E PERMISSÕES -------------------------------------------

def login_required(funcao):
    @wraps(funcao)
    def verificar(*args, **kwargs):
        if not usuario_atual():
            return render_template(
                "error.html",
                codigo=401,
                titulo="Não autorizado",
                mensagem="Entre na sua conta para acessar esta página.",
            ), 401
        return funcao(*args, **kwargs)
    return verificar


def admin_required(funcao):
    @wraps(funcao)
    @login_required
    def verificar(*args, **kwargs):
        if usuario_atual().get("funcao") != "admin":
            return render_template(
                "error.html",
                codigo=403,
                titulo="Acesso restrito",
                mensagem="Esta página é exclusiva para administradores.",
            ), 403
        return funcao(*args, **kwargs)
    return verificar


@app.context_processor
def dados_globais():
    return {"usuario_logado": usuario_publico(usuario_atual())}


@app.after_request
def impedir_cache_privado(resposta):
    if session.get("user_id"):
        resposta.headers["Cache-Control"] = "no-store"
    return resposta


# PÁGINAS GERAIS ------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/favicon.ico")
def favicon():
    return app.send_static_file("icons/favicon(1).ico")


# CADASTRO, LOGIN E LOGOUT --------------------------------------------

def criar_usuario(nome, email, senha, funcao="comum"):
    usuarios = carregar_usuarios()
    usuarios.append({
        "id": proximo_id(usuarios),
        "nome": nome,
        "email": email,
        "senha_hash": generate_password_hash(senha, method="pbkdf2:sha256"),
        "foto_perfil": AVATAR,
        "data_cadastro": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "funcao": funcao,
        "excluido": False,
    })
    salvar_usuarios(usuarios)


@app.route("/cadastro", methods=["GET", "POST"])
@app.route("/register", methods=["GET", "POST"])
def cadastro():
    if request.method == "POST":
        nome = request.form.get("nome", "").strip()
        email = request.form.get("email", "").strip().lower()
        senha = request.form.get("senha", "")
        confirmar = request.form.get("confirmar_senha", senha)

        if not nome or not email or not senha:
            erro = "Preencha todos os campos."
        elif senha != confirmar:
            erro = "As senhas não coincidem."
        elif len(senha) < 8:
            erro = "A senha precisa ter pelo menos 8 caracteres."
        elif buscar_email(email):
            erro = "E-mail já cadastrado."
        else:
            criar_usuario(nome, email, senha)
            flash("Cadastro realizado. Faça login para continuar.", "success")
            return redirect(url_for("login"))

        return render_template("cadastro.html", erro=erro, nome=nome, email=email)

    return render_template("cadastro.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        senha = request.form.get("senha", "")
        usuario = buscar_email(email)

        if not usuario or usuario.get("excluido", False) or not check_password_hash(
            usuario["senha_hash"], senha
        ):
            return render_template(
                "login.html", erro="E-mail ou senha incorretos.", email=email
            )

        session.clear()
        session["user_id"] = usuario["id"]
        session["funcao"] = usuario["funcao"]
        session.permanent = bool(request.form.get("lembrar"))
        flash("Login realizado com sucesso.", "success")
        return redirect(url_for("profile"))

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


# PERFIL E EDIÇÃO -----------------------------------------------------

@app.route("/profile")
@app.route("/perfil")
@login_required
def profile():
    return render_template("profile.html", usuario=usuario_publico(usuario_atual()))


def salvar_foto(arquivo, user_id):
    if not arquivo or not arquivo.filename:
        return None

    nome = secure_filename(arquivo.filename)
    if "." not in nome or nome.rsplit(".", 1)[-1].lower() not in EXTENSOES_PERMITIDAS:
        raise ValueError("Use uma imagem PNG, JPG ou WEBP.")

    UPLOADS.mkdir(parents=True, exist_ok=True)
    extensao = nome.rsplit(".", 1)[-1].lower()
    destino = UPLOADS / f"usuario_{user_id}.{extensao}"
    arquivo.save(destino)
    return f"static/uploads/{destino.name}"


@app.route("/perfil/editar", methods=["GET", "POST"])
@app.route("/usuarios/<int:id_usuario>/editar", methods=["GET", "POST"])
@login_required
def editar(id_usuario=None):
    atual = usuario_atual()
    alvo_id = int(id_usuario or atual["id"])

    if alvo_id != int(atual["id"]) and atual["funcao"] != "admin":
        abort(403)

    usuario = buscar_id(alvo_id)
    if not usuario:
        abort(404)

    if request.method == "POST":
        nome = request.form.get("nome", "").strip()
        email = request.form.get("email", "").strip().lower()
        senha = request.form.get("senha", "")

        if not nome or not email:
            erro = "Nome e e-mail são obrigatórios."
        elif buscar_email(email, ignorar_id=alvo_id):
            erro = "E-mail já cadastrado."
        elif senha and len(senha) < 8:
            erro = "A nova senha precisa ter pelo menos 8 caracteres."
        else:
            usuario["nome"] = nome
            usuario["email"] = email
            if senha:
                usuario["senha_hash"] = generate_password_hash(
                    senha, method="pbkdf2:sha256"
                )

            try:
                foto = salvar_foto(request.files.get("foto_perfil"), alvo_id)
            except ValueError as erro:
                return render_template(
                    "editar.html", usuario=usuario_publico(usuario),
                    id_usuario=alvo_id, erro=str(erro)
                )

            if foto:
                usuario["foto_perfil"] = foto

            usuarios = carregar_usuarios()
            usuarios = [u if int(u["id"]) != alvo_id else usuario for u in usuarios]
            salvar_usuarios(usuarios)

            if alvo_id == int(atual["id"]):
                session["email"] = email
            flash("Dados atualizados com sucesso.", "success")
            return redirect(
                url_for("profile") if alvo_id == int(atual["id"])
                else url_for("admin_dashboard")
            )

        return render_template(
            "editar.html", usuario=usuario_publico(usuario),
            id_usuario=alvo_id, erro=erro
        )

    return render_template(
        "editar.html", usuario=usuario_publico(usuario), id_usuario=alvo_id
    )


def alterar_status(user_id, desativado):
    usuarios = carregar_usuarios()
    usuario = next((u for u in usuarios if int(u["id"]) == int(user_id)), None)
    if not usuario:
        abort(404)

    usuario["excluido"] = bool(desativado)
    salvar_usuarios(usuarios)
    flash("Conta atualizada.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/perfil/excluir", methods=["POST"])
@login_required
def excluir_propria_conta():
    alterar_status(session["user_id"], True)
    session.clear()
    return redirect(url_for("index"))


@app.route("/usuarios/<int:id_usuario>/excluir", methods=["POST"])
@login_required
def excluir(id_usuario):
    if int(id_usuario) == int(session["user_id"]):
        return excluir_propria_conta()
    if usuario_atual()["funcao"] != "admin":
        abort(403)
    return alterar_status(id_usuario, True)


# ADMINISTRAÇÃO -------------------------------------------------------

@app.route("/admin")
@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    usuarios = carregar_usuarios()
    ativos = [u for u in usuarios if not u.get("excluido", False)]
    return render_template(
        "admin_dashboard.html",
        usuarios=[usuario_publico(u) for u in usuarios],
        total=len(usuarios),
        ativos=len(ativos),
        excluidos=len(usuarios) - len(ativos),
        administradores=sum(u.get("funcao") == "admin" for u in ativos),
    )


@app.route("/admin/usuarios/novo", methods=["GET", "POST"])
@admin_required
def admin_novo_usuario():
    if request.method == "POST":
        nome = request.form.get("nome", "").strip()
        email = request.form.get("email", "").strip().lower()
        senha = request.form.get("senha", "")
        funcao = request.form.get("funcao", "comum")

        if not nome or not email or len(senha) < 8:
            erro = "Informe nome, e-mail e senha com pelo menos 8 caracteres."
        elif funcao not in {"comum", "admin"}:
            erro = "Selecione uma função válida."
        elif buscar_email(email):
            erro = "E-mail já cadastrado."
        else:
            criar_usuario(nome, email, senha, funcao)
            flash("Usuário criado.", "success")
            return redirect(url_for("admin_dashboard"))

        return render_template("admin_usuario.html", erro=erro)

    return render_template("admin_usuario.html")


@app.route("/admin/usuarios/<int:user_id>/status", methods=["POST"])
@admin_required
def admin_status_usuario(user_id):
    desativado = request.form.get("excluido") == "true"
    if int(user_id) == int(session["user_id"]) and desativado:
        flash("Você não pode desativar sua própria conta.", "error")
        return redirect(url_for("admin_dashboard"))
    return alterar_status(user_id, desativado)


@app.route("/admin/usuarios/<int:user_id>/funcao", methods=["POST"])
@admin_required
def admin_alterar_funcao(user_id):
    funcao = request.form.get("funcao")
    if funcao not in {"admin", "comum"}:
        abort(400)
    if int(user_id) == int(session["user_id"]) and funcao != "admin":
        flash("Você não pode remover sua própria função administrativa.", "error")
        return redirect(url_for("admin_dashboard"))

    usuarios = carregar_usuarios()
    usuario = next((u for u in usuarios if int(u["id"]) == int(user_id)), None)
    if not usuario:
        abort(404)

    usuario["funcao"] = funcao
    salvar_usuarios(usuarios)
    if int(user_id) == int(session["user_id"]):
        session["funcao"] = funcao
    flash("Função atualizada.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/usuarios")
@admin_required
def listar():
    return redirect(url_for("admin_dashboard"))


@app.route("/usuarios/<int:id_usuario>")
@admin_required
def consultar(id_usuario):
    usuario = buscar_id(id_usuario, incluir_inativos=True)
    if not usuario:
        abort(404)
    return render_template(
        "usuario.html", id_usuario=id_usuario, usuario=usuario_publico(usuario)
    )


# CALCULADORAS --------------------------------------------------------

@app.route("/calcular", methods=["POST"])
def calcular():
    try:
        operacao = request.form["op"]
        a = float(request.form["a"])
        b = float(request.form["b"])
    except (KeyError, ValueError):
        abort(400)
    return redirect(url_for("math", op=operacao, a=a, b=b))


@app.route("/math/<op>/<float(signed=True):a>/<float(signed=True):b>")
def math(op, a, b):
    operacoes = {
        "soma": (a + b, "Soma", "+"),
        "subtracao": (a - b, "Subtração", "-"),
        "multiplicacao": (a * b, "Multiplicação", "×"),
    }

    if op == "divisao":
        resultado = "Não é possível dividir por zero." if b == 0 else a / b
        nome, simbolo = "Divisão", "÷"
    elif op in operacoes:
        resultado, nome, simbolo = operacoes[op]
    else:
        abort(400)

    return render_template(
        "math.html", nome=nome, simbolo=simbolo,
        a=a, b=b, resultado=resultado
    )


@app.route("/calcular-imc", methods=["POST"])
@login_required
def calcular_imc():
    try:
        peso = float(request.form["peso"])
        altura = float(request.form["altura"]) / 100
        idade = int(request.form["idade"])
        sexo = request.form["sexo"]
    except (KeyError, ValueError):
        abort(400)

    if peso <= 0 or not 0.5 <= altura <= 2.5 or idade <= 0:
        abort(400)
    if sexo not in {"masculino", "feminino"}:
        abort(400)

    usuarios = carregar_usuarios()
    usuario = next(u for u in usuarios if int(u["id"]) == int(session["user_id"]))
    usuario.update(peso=peso, altura=altura, idade=idade, sexo=sexo)
    salvar_usuarios(usuarios)
    return redirect(url_for("imc", peso=peso, altura=altura, idade=idade, sexo=sexo))


@app.route("/imc/<float:peso>/<float:altura>/<int:idade>/<sexo>")
@login_required
def imc(peso, altura, idade, sexo):
    if peso <= 0 or altura <= 0 or sexo not in {"masculino", "feminino"}:
        abort(400)

    valor_imc = peso / altura ** 2
    if valor_imc < 18.5:
        classificacao, cor = "Magreza", "azul"
    elif valor_imc < 25:
        classificacao, cor = "Normal", "verde"
    elif valor_imc < 30:
        classificacao, cor = "Sobrepeso", "amarelo"
    else:
        classificacao, cor = "Obesidade", "vermelho"

    posicao = max(0, min(100, (valor_imc - 10) / 30 * 100))
    gordura = 1.20 * valor_imc + 0.23 * idade - (
        16.2 if sexo == "masculino" else 5.4
    )
    limites = (
        [(2, "Essencial"), (6, "Atlético"), (14, "Fitness"), (25, "Aceitável")]
        if sexo == "masculino"
        else [(10, "Essencial"), (14, "Atlético"), (21, "Fitness"), (32, "Aceitável")]
    )
    gordura_classificacao = next(
        (nome for limite, nome in limites if gordura < limite), "Obesidade"
    )
    recomendacoes = {
        "Essencial": "Essa faixa representa uma quantidade mínima de gordura corporal necessária para funções do organismo.",
        "Atlético": "A estimativa está na faixa classificada como atlética pela referência utilizada.",
        "Fitness": "A estimativa está na faixa classificada como fitness pela referência utilizada.",
        "Aceitável": "A estimativa está dentro da faixa considerada aceitável pela referência utilizada.",
        "Obesidade": "A estimativa está acima da faixa considerada aceitável pela referência utilizada. Para uma avaliação real, procure orientação profissional.",
    }

    return render_template(
        "imc.html", peso=peso, altura=altura, idade=idade, sexo=sexo,
        imc=valor_imc, classificacao=classificacao, cor=cor,
        peso_minimo=18.5 * altura ** 2, peso_maximo=24.9 * altura ** 2,
        gordura=gordura, gordura_classificacao=gordura_classificacao,
        recomendacao=recomendacoes[gordura_classificacao],
        posicao_ponteiro=posicao,
    )


# ERROS ----------------------------------------------------------------

@app.errorhandler(404)
def pagina_nao_encontrada(_erro):
    return render_template(
        "error.html", codigo=404,
        titulo="Página não encontrada",
        mensagem="A página solicitada não existe.",
    ), 404


@app.errorhandler(413)
def arquivo_muito_grande(_erro):
    return render_template(
        "error.html", codigo=413,
        titulo="Arquivo muito grande",
        mensagem="A imagem deve ter no máximo 5 MB.",
    ), 413


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=os.getenv("FLASK_DEBUG") == "1")