from flask import Blueprint, flash, redirect, render_template, request, url_for

from core import servicios
from core.servicios import ErrorDeNegocio
from mqtt_client import publicar

bp = Blueprint("web", __name__, template_folder="templates")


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

    return render_template("trabajadores.html",
                           trabajadores=servicios.listar_trabajadores())


@bp.route("/bovedas", methods=["GET", "POST"])
def bovedas():
    if request.method == "POST":
        servicios.crear_boveda(
            nombre=request.form["nombre"].strip(),
            nivel_seguridad=int(request.form.get("nivel_seguridad", 1)),
        )
        flash("Bóveda creada.", "ok")
        return redirect(url_for("web.bovedas"))

    return render_template("bovedas.html",
                           bovedas=servicios.listar_bovedas(),
                           trabajadores=servicios.listar_trabajadores())


@bp.post("/bovedas/<int:boveda_id>/acceso")
def otorgar(boveda_id):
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


@bp.post("/bovedas/<int:boveda_id>/acceso/<int:trabajador_id>/revocar")
def revocar(boveda_id, trabajador_id):
    try:
        if servicios.revocar_acceso(boveda_id, trabajador_id):
            publicar(f"banco/boveda/{boveda_id}/acceso",
                     {"evento": "revocado", "boveda_id": boveda_id,
                      "trabajador_id": trabajador_id})
            flash("Acceso revocado.", "ok")
    except ErrorDeNegocio as e:
        flash(str(e), "error")
    return redirect(url_for("web.bovedas"))


@bp.route("/movimientos", methods=["GET", "POST"])
def movimientos():
    if request.method == "POST":
        try:
            mov = servicios.registrar_movimiento(
                cuenta=request.form["cuenta"].strip(),
                tipo=request.form["tipo"],
                monto=request.form["monto"],
                trabajador_id=int(request.form["trabajador_id"]),
                boveda_id=int(request.form["boveda_id"]) if request.form.get("boveda_id") else None,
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
        bovedas=servicios.listar_bovedas(),
        tipos=sorted(servicios.TIPOS_VALIDOS),
    )