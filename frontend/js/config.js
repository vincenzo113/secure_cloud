// Runtime configuration. In the container this file is the only one to replace (e.g. from a ConfigMap).
// apiBase "" = the API is on the same origin as the page (reverse proxy / ingress routes /api to the backend).
window.APP_CONFIG = {
  apiBase: "",
};
