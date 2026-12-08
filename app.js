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
})();
