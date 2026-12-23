// got has to retry a refused connection and give its error in the end. Without our patch, it gives
// another error after the first attempt, and the retry it still makes ends the whole program.
"use strict";

const assert = require("node:assert/strict");
const net = require("node:net");

const got = require(process.argv[2]);

const server = net.createServer().listen(0, "127.0.0.1", () => {
	const { port } = server.address();
	server.close(async () => {
		let retries = 0;
		const request = got(`http://127.0.0.1:${port}`, {
			retry: {
				limit: 2,
				calculateDelay: ({ computedValue }) => (computedValue ? 50 : 0),
			},
			hooks: { beforeRetry: [() => void retries++] },
		});
		await assert.rejects(request, { code: "ECONNREFUSED" });
		assert.equal(retries, 2);
		console.log("got retries a refused connection");
	});
});
