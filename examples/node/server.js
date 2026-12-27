const http = require("node:http");

const server = http.createServer((req, res) => {
  res.setHeader("Content-Type", "application/json");
  const products = () => res.end('{"products":[]}');

  switch (req.url) {
    case "/ready":
      return res.end('{"ready":true}');
    case "/products":
      return products();
    case "/slow":
      return setTimeout(products, 400);
    default:
      res.statusCode = 404;
      res.end('{"error":"Not found"}');
  }
});

server.listen(0, "127.0.0.1", () => {
  console.log(`Listening on 127.0.0.1 port ${server.address().port}`);
});
