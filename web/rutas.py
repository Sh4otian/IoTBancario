from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from core import servicios
from core.acceso import (codigo_trabajador, enrolamientos_pendientes, estados_enrolamiento,
                         iniciar_enrolamiento, listar_eventos_puerta, ocupante_boveda, ultimo_reporte)
from core.servicios import ErrorDeNegocio
from core.usuarios_web import intentar_login
from mqtt_client import publicar

bp = Blueprint("web", __name__, template_folder="templates")

ETIQUETAS_ESTADO = {
    "pendiente_tarjeta": "Falta tarjeta",
    "pendiente_huella": "Falta huella",
    "pendiente_pin": "Falta PIN",
    "completo": "Completo",
}


@bp.before_request
def exigir_sesion():
    """Todas las páginas requieren sesión, excepto el login."""
    if request.endpoint == "web.login":
        return None
    if not session.get("usuario"):
        return redirect(url_for("web.login"))
    return None


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        usuario = request.form.get("usuario", "").strip().lower()
        entro, espera = intentar_login(usuario, request.form.get("password", ""))
        if entro:
            session.clear()          # evita fijación de sesión
            session["usuario"] = usuario
            return redirect(url_for("web.movimientos"))
        if espera:
            flash(f"Demasiados intentos fallidos. Intenta de nuevo en {espera // 60 + 1} min.", "error")
        else:
            flash("Usuario o contraseña incorrectos.", "error")
    return render_template("login.html")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("web.login"))


@bp.get("/")
def inicio():
    return redirect(url_for("web.movimientos"))


@bp.route("/trabajadores", methods=["GET", "POST"])
def trabajadores():
    if request.method == "POST":
        try:
            servicios.crear_trabajador(
                nombre=request.form["nombre"].strip(),
                puesto=request.form["puesto"].strip(),
                email=request.form["email"].strip().lower(),
            )
            flash("Trabajador registrado.", "ok")
        except ErrorDeNegocio as e:
            flash(str(e), "error")
        return redirect(url_for("web.trabajadores"))

    estados = estados_enrolamiento()
    return render_template(
        "trabajadores.html",
        trabajadores=servicios.listar_trabajadores(),
        estados={tid: ETIQUETAS_ESTADO[e] for tid, e in estados.items()},
        pendientes=enrolamientos_pendientes(),
        reporte_conteo=ultimo_reporte("CONTEO"),
        reporte_lista=ultimo_reporte("LISTA"),
    )


@bp.post("/trabajadores/<int:trabajador_id>/enrolar")
def enrolar(trabajador_id):
    """Deja pendiente el alta. La tarjeta, la huella y el PIN se capturan en la puerta 6."""
    try:
        iniciar_enrolamiento(trabajador_id)
        flash("Alta pendiente. Un administrador debe completarla en la puerta 6 en los próximos 15 minutos.", "ok")
    except ErrorDeNegocio as e:
        flash(str(e), "error")
    return redirect(url_for("web.trabajadores"))


@bp.get("/bovedas")
def bovedas():
    return render_template("bovedas.html",
                           boveda=servicios.obtener_boveda(),
                           trabajadores=servicios.listar_trabajadores(),
                           ocupante=ocupante_boveda())


@bp.post("/bovedas/acceso")
def otorgar():
    boveda_id = servicios.obtener_boveda()["id"]
    trabajador_id = int(request.form["trabajador_id"])
    try:
        if servicios.otorgar_acceso(boveda_id, trabajador_id):
            publicar(f"banco/boveda/{boveda_id}/acceso",
                     {"evento": "otorgado", "boveda_id": boveda_id,
                      "trabajador_id": trabajador_id})
            flash("Acceso otorgado.", "ok")
    except ErrorDeNegocio as e:
        flash(str(e), "error")
    return redirect(url_for("web.bovedas"))


@bp.post("/bovedas/bodo")
def simular_bodo():
    """Respaldo web del botón de Bodo: manda la misma solicitud que el ESP32 simulado.
    El resultado (ABRIR o DENEGAR) queda en Eventos de puerta."""
    try:
        codigo = codigo_trabajador(int(request.form["trabajador_id"]))
        if codigo is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        publicar("boveda/puerta/solicitud",
                 {"evento": "VERIFICACION_SIMULADA", "puerta": "bodo", "id": codigo})
        flash("Solicitud enviada a Bodo (simulada). Revisa Eventos de puerta.", "ok")
    except ErrorDeNegocio as e:
        flash(str(e), "error")
    return redirect(url_for("web.bovedas"))


@bp.post("/bovedas/acceso/<int:trabajador_id>/revocar")
def revocar(trabajador_id):
    boveda_id = servicios.obtener_boveda()["id"]
    try:
        if servicios.revocar_acceso(boveda_id, trabajador_id):
            publicar(f"banco/boveda/{boveda_id}/acceso",
                     {"evento": "revocado", "boveda_id": boveda_id,
                      "trabajador_id": trabajador_id})
            flash("Acceso revocado.", "ok")
    except ErrorDeNegocio as e:
        flash(str(e), "error")
    return redirect(url_for("web.bovedas"))


@bp.get("/eventos")
def eventos():
    return render_template("eventos.html", eventos=listar_eventos_puerta())


@bp.route("/movimientos", methods=["GET", "POST"])
def movimientos():
    if request.method == "POST":
        try:
            mov = servicios.registrar_movimiento(
                cuenta=request.form["cuenta"].strip(),
                tipo=request.form["tipo"],
                monto=request.form["monto"],
                trabajador_id=int(request.form["trabajador_id"]),
                cuenta_destino=request.form.get("cuenta_destino", "").strip() or None,
            )
            publicar(f"banco/movimientos/{mov['tipo']}", mov)
            flash("Movimiento registrado.", "ok")
        except ErrorDeNegocio as e:
            flash(str(e), "error")
        return redirect(url_for("web.movimientos"))

    return render_template(
        "movimientos.html",
        movimientos=servicios.listar_movimientos(),
        trabajadores=servicios.listar_trabajadores(),
        tipos=sorted(servicios.TIPOS_VALIDOS),
    )
