// Presentation only. RDFLib on the server is authoritative for syntax and semantics.
const tokens = /(#.*$)|(\b(?:PREFIX|BASE)\b|@(?:prefix|base)\b)|(<(?:[^<>\n\\]|\\.)*>?)|("""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|"(?:[^"\n\\]|\\.)*"?|'(?:[^'\n\\]|\\.)*'?|@[a-zA-Z]+(?:-[a-zA-Z0-9]+)*)|((?:[\w-]+)?:[\w.-]*[\w-]|(?:[\w-]+):)|(\b(?:a|true|false)\b)|([;,.[\]()])/gm;
const styles = ["comment", "keyword", "iri", "string", "term", "keyword", "punct"];

export function turtleEditor(textarea, backdrop) {
  function sync() {
    backdrop.scrollTop = textarea.scrollTop;
    backdrop.scrollLeft = textarea.scrollLeft;
  }

  function paint() {
    const text = textarea.value;
    const content = document.createDocumentFragment();
    let end = 0;
    for (const token of text.matchAll(tokens)) {
      content.append(document.createTextNode(text.slice(end, token.index)));
      const span = document.createElement("span");
      span.className = `ttl-${styles[token.slice(1).findIndex((group) => group !== undefined)]}`;
      span.textContent = token[0];
      content.append(span);
      end = token.index + token[0].length;
    }
    content.append(document.createTextNode(`${text.slice(end)}\n`));
    backdrop.replaceChildren(content);
    sync();
  }

  textarea.addEventListener("input", paint);
  textarea.addEventListener("scroll", sync);
  return (text) => {
    textarea.value = text;
    paint();
  };
}
