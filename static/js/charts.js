// Tooltips for the charts. A [data-chart] holds an <svg> with its [data-point] elements in
// time order: data-x is the position in percent, <title> the text with the value on the
// first line. A line chart also has a [data-cursor], which marks data-x and data-y.
// Without JavaScript the browser shows the titles by itself.
(function () {
  "use strict";

  var tip = document.createElement("div");
  tip.className = "chart-tip";
  tip.setAttribute("role", "status");
  var chart = null; // the one that shows the tooltip, and its point
  var point = null;

  function chartAt(target) {
    return target && target.closest ? target.closest("[data-chart]") : null;
  }

  function pointsOf(element) {
    return Array.from(element.querySelectorAll("[data-point]"));
  }

  function textOf(element) {
    var title = element.querySelector("title");
    if (title) {
      // Taken away from the browser, which would show it a second time.
      element.dataset.text = title.textContent;
      title.remove();
    }
    return element.dataset.text;
  }

  function moveCursor(visible) {
    var cursor = chart.querySelector("[data-cursor]");
    if (!cursor) {
      return;
    }
    cursor.setAttribute("visibility", visible ? "visible" : "hidden");
    var line = cursor.querySelector("line");
    var dot = cursor.querySelector("circle");
    line.setAttribute("x1", point.dataset.x + "%");
    line.setAttribute("x2", point.dataset.x + "%");
    dot.setAttribute("cx", point.dataset.x + "%");
    dot.setAttribute("cy", point.dataset.y + "%");
    // Without a successful check there is no point on the line.
    dot.setAttribute("visibility", point.dataset.y ? "inherit" : "hidden");
  }

  function leave() {
    if (point) {
      point.classList.remove("is-active");
      moveCursor(false);
      point = null;
    }
  }

  function hide() {
    if (chart) {
      leave();
      tip.remove();
      chart = null;
    }
  }

  function show(newChart, newPoint) {
    if (!newPoint || newPoint === point) {
      return;
    }
    if (newChart !== chart) {
      hide();
      chart = newChart;
      chart.appendChild(tip);
    }
    leave();
    point = newPoint;
    point.classList.add("is-active");
    moveCursor(true);

    tip.replaceChildren();
    textOf(point).split("\n").forEach(function (text, index) {
      var line = document.createElement(index === 0 ? "strong" : "div");
      line.textContent = text;
      tip.appendChild(line);
    });
    var center = (chart.clientWidth * point.dataset.x) / 100;
    var left = Math.min(center - tip.offsetWidth / 2, chart.clientWidth - tip.offsetWidth);
    tip.style.left = Math.max(left, 0) + "px";
  }

  function followPointer(event) {
    var target = chartAt(event.target);
    if (!target) {
      hide();
      return;
    }
    var box = target.getBoundingClientRect();
    var x = ((event.clientX - box.left) * 100) / box.width;
    var nearest = null;
    pointsOf(target).forEach(function (element) {
      if (!nearest || Math.abs(element.dataset.x - x) < Math.abs(nearest.dataset.x - x)) {
        nearest = element;
      }
    });
    show(target, nearest);
  }

  // On the document, so charts that htmx swaps in later work too.
  document.addEventListener("pointermove", followPointer);
  document.addEventListener("pointerdown", followPointer);
  // A finger leaves the page whenever it is lifted. Its tooltip stays, until the next touch
  // beside the chart or until the browser takes over the gesture to scroll.
  document.addEventListener("pointercancel", hide);
  document.documentElement.addEventListener("pointerleave", function (event) {
    if (event.pointerType !== "touch") {
      hide();
    }
  });

  document.addEventListener("focusin", function (event) {
    var target = chartAt(event.target);
    if (target && event.target.matches(":focus-visible")) {
      show(target, pointsOf(target).pop());
    }
  });
  document.addEventListener("focusout", function (event) {
    // Not when the focus moves to the chart that shows the tooltip.
    if (chart && chart.contains(event.target)) {
      hide();
    }
  });

  document.addEventListener("keydown", function (event) {
    var target = chartAt(event.target);
    if (!target) {
      return;
    }
    if (event.key === "Escape") {
      hide();
      return;
    }
    var points = pointsOf(target);
    var index = points.indexOf(point);
    var next = {
      ArrowLeft: index - 1,
      ArrowRight: index + 1,
      Home: 0,
      End: points.length - 1,
    }[event.key];
    if (next !== undefined) {
      event.preventDefault();
      show(target, points[next]);
    }
  });
})();
