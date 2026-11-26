const routes = ["overview", "cases", "collection", "runs", "evidence"];

export function activeRoute() {
  const [name, segment, id] = (location.hash.slice(1) || "overview").split("/");
  const base = {name: routes.includes(name) ? name : "overview", id: null, caseId: null};
  if (base.name === "collection") {
    // #collection/<id> 或 #collection/case/<caseId>
    if (segment === "case") return {...base, caseId: /^\d+$/.test(id || "") ? Number(id) : null};
    return {...base, id: /^\d+$/.test(segment || "") ? Number(segment) : null};
  }
  base.id = /^\d+$/.test(segment || "") ? Number(segment) : null;
  return base;
}

export function navigate(route) {
  location.hash = route;
}

export { routes };
