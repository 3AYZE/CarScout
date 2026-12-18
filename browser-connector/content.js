(async () => {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const started = Date.now();
  while (document.readyState !== "complete" && Date.now() - started < 1200) await sleep(80);
  const read = () => {
    const main = document.querySelector('[role="main"]') || document.body;
    return ((main && main.innerText) || "").replace(/\uFFFC/g, "").slice(0, 60000);
  };
  // Facebook can render the listing after the tab reports "complete".
  let text = read();
  for (let i = 0; i < 15; i++) {
    if (text.length > 120 && text.split("\n").filter(line => line.trim()).length >= 6) break;
    await sleep(120);
    text = read();
  }
  await sleep(120);
  return {text: read()};
})();
