(function () {
  // Confirmación antes de borrar (formularios con data-confirm)
  var dlg = document.getElementById("confirm-dlg");
  var pending = null;
  document.addEventListener("submit", function (e) {
    var f = e.target;
    var msg = f.getAttribute && f.getAttribute("data-confirm");
    if (!msg || f.__ok) return;
    e.preventDefault();
    if (dlg && dlg.showModal) {
      pending = f;
      document.getElementById("confirm-msg").textContent = msg;
      dlg.showModal();
    } else if (window.confirm(msg)) {
      f.__ok = true; f.submit();
    }
  });
  if (dlg) {
    document.getElementById("confirm-yes").addEventListener("click", function () {
      dlg.close();
      if (pending) { pending.__ok = true; pending.submit(); pending = null; }
    });
    document.getElementById("confirm-no").addEventListener("click", function () { dlg.close(); pending = null; });
  }

  // Menú "Más" en el celular
  var sheet = document.getElementById("sheet");
  var mas = document.getElementById("btn-mas");
  if (mas && sheet) {
    mas.addEventListener("click", function () { sheet.classList.add("open"); });
    sheet.addEventListener("click", function (e) { if (e.target === sheet) sheet.classList.remove("open"); });
  }

  // Autoenvío de filtros (selects marcados)
  document.querySelectorAll("[data-autosubmit]").forEach(function (el) {
    el.addEventListener("change", function () { el.form.submit(); });
  });

  // Mostrar/ocultar campo de monto cobrado parcial
  var est = document.getElementById("estado");
  var parcial = document.getElementById("box-cobrado");
  if (est && parcial) {
    var t = function () { parcial.style.display = est.value === "parcial" ? "" : "none"; };
    est.addEventListener("change", t); t();
  }

  // Precio del servicio sugerido en ingresos (solo completa si el campo está vacío)
  var sv = document.getElementById("servicio_id");
  var imp = document.getElementById("importe");
  if (sv && imp) {
    var otro = document.getElementById("box-otro");
    var upd = function () {
      if (otro) otro.style.display = sv.value === "" ? "" : "none";
      var p = sv.options[sv.selectedIndex].getAttribute("data-precio");
      if (p && imp.value === "") imp.value = p;
    };
    sv.addEventListener("change", upd); upd();
  }

  // Simulador de ejemplo (solo en pantalla, no guarda nada)
  var sim = document.getElementById("sim");
  if (sim) {
    var g = function (id) { return parseFloat(document.getElementById(id).value.replace(",", ".")); };
    var f = function (n) { return isFinite(n) ? n.toLocaleString("es-AR", { maximumFractionDigits: 2 }) : "—"; };
    var calc = function () {
      var precio = g("sim-precio"), cant = g("sim-cant"), uso = g("sim-uso");
      var cu = precio / cant;
      document.getElementById("sim-cu").textContent = "$ " + f(cu);
      document.getElementById("sim-cs").textContent = "$ " + f(cu * uso);
      document.getElementById("sim-r").textContent = f(Math.floor(cant / uso)) + " servicios";
    };
    sim.addEventListener("input", calc); calc();
  }

  // Deudas: mostrar solo las opciones que corresponden
  var amb = document.getElementById("ambito");
  var boxT = document.getElementById("box-trat");
  if (amb && boxT) {
    var link = document.getElementById("box-gasto-link"), cat = document.getElementById("box-gasto-cat");
    var tt = function () {
      boxT.style.display = amb.value === "negocio" ? "" : "none";
      var r = document.querySelector("input[name=tratamiento]:checked");
      var v = r ? r.value : "sin_gasto";
      link.style.display = v === "ya_registrado" ? "" : "none";
      cat.style.display = v === "registrar_cuotas" ? "" : "none";
    };
    amb.addEventListener("change", tt);
    document.querySelectorAll("input[name=tratamiento]").forEach(function (r) { r.addEventListener("change", tt); });
    tt();
  }

  // Compra con varios productos: líneas, subtotales y total automáticos
  var cont = document.getElementById("lineas");
  if (cont) {
    var tpl = document.getElementById("tpl-linea");
    var fmt = function (n) { return "$ " + n.toLocaleString("es-AR", { maximumFractionDigits: 2 }); };
    var val = function (el) { var v = parseFloat(el.value); return isFinite(v) ? v : 0; };
    var recalcular = function () {
      var total = 0, inv = 0;
      cont.querySelectorAll("[data-linea]").forEach(function (ln) {
        var sub = Math.round(val(ln.querySelector("[data-precio]")) * val(ln.querySelector("[data-cant]")) * 100) / 100;
        ln.querySelector("[data-sub]").textContent = fmt(sub);
        total += sub;
        if (ln.querySelector("[data-insumo]").value) inv += sub;
      });
      document.getElementById("total-general").textContent = fmt(total);
      document.getElementById("total-split").textContent =
        "A inventario: " + fmt(inv) + " · Gasto directo: " + fmt(total - inv);
    };
    var estadoInsumo = function (ln) {
      var sel = ln.querySelector("[data-insumo]"), box = ln.querySelector("[data-factor-box]");
      var op = sel.options[sel.selectedIndex];
      box.hidden = !sel.value;
      var un = op.getAttribute("data-unidad");
      ln.querySelector("[data-unidad-txt]").textContent = (sel.value && un) ? "(en " + un + ")" : "";
      var ct = op.getAttribute("data-contenido"), fac = ln.querySelector("[name=it_factor]");
      if (sel.value && ct && fac && (fac.value === "" || Number(fac.value) === 1)) fac.value = ct;  // presentación ya cargada
      var cat = ln.querySelector("[name=it_categoria]");
      if (sel.value) { for (var i = 0; i < cat.options.length; i++) { if (cat.options[i].value === "Materiales") cat.value = "Materiales"; } }
    };
    cont.querySelectorAll("[data-linea]").forEach(estadoInsumo);
    cont.addEventListener("input", recalcular);
    cont.addEventListener("change", function (e) {
      if (e.target.matches("[data-insumo]")) estadoInsumo(e.target.closest("[data-linea]"));
      recalcular();
    });
    cont.addEventListener("click", function (e) {
      var b = e.target.closest("[data-quitar]");
      if (!b) return;
      var ln = b.closest("[data-linea]");
      if (cont.querySelectorAll("[data-linea]").length > 1) { ln.remove(); }
      else { ln.querySelectorAll("input:not([name=it_factor])").forEach(function (x) { x.value = ""; });
        ln.querySelectorAll("select").forEach(function (x) { x.selectedIndex = 0; }); estadoInsumo(ln); }
      recalcular();
    });
    document.getElementById("add-linea").addEventListener("click", function () {
      cont.appendChild(tpl.content.cloneNode(true));
      var ult = cont.querySelectorAll("[data-linea]"); ult = ult[ult.length - 1];
      var nom = ult.querySelector("[name=it_nombre]"); if (nom) nom.focus();
      recalcular();
    });
    recalcular();
  }
})();

(function () {
  var f = document.querySelector("form[data-presentacion]");
  if (!f) return;
  var out = f.querySelector("[data-resumen]");
  var v = function (n) { var e = f.elements[n]; if (!e || e.value === "") return null; var x = parseFloat(String(e.value).replace(",", ".")); return isNaN(x) ? null : x; };
  var fm = function (x) { return (Math.round(x * 100) / 100).toLocaleString("es-AR"); };
  var calc = function () {
    var cont = v("contenido_envase"), st = v("stock_envases"), ce = v("costo_envase");
    var un = (f.elements["unidad"].value || "unidades").trim(), env = (f.elements["envase"].value || "envase").trim();
    var t = [];
    var envp = (st === 1 || /s$/i.test(env)) ? env : env + (/[aeiou]$/i.test(env) ? "s" : "es");
    if (cont && st !== null) t.push(fm(st) + " " + envp + " × " + fm(cont) + " " + un + " = " + fm(st * cont) + " " + un + " en total");
    else if (cont) t.push(fm(cont) + " " + un + " por " + env);
    else if (st !== null) t.push(fm(st) + " " + un + " en stock");
    if (ce !== null) t.push("costo por " + (cont ? un + ": $ " + fm(ce / cont) : "unidad: $ " + fm(ce)) + (cont ? " (envase: $ " + fm(ce) + ")" : ""));
    out.textContent = t.length ? t.join(" · ") : "completá contenido y stock para ver el total.";
  };
  f.addEventListener("input", calc);
  calc();
})();
