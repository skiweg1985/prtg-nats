# SMTP check

Measures how long an SMTP server takes to connect, greet, switch to TLS and
greet again. It does not sign in and sends no mail.

Deploy the sensor and add a Script v2 sensor per port in PRTG:

```text
--host %host --port 587
--host %host --port 465 --security tls
--host %host --port 25 --security none
```

**Response Time** is the only channel. Add limits to it in PRTG, such as a
warning at 2500 ms and an error at 5000 ms.

By default the certificate has to be valid for the name in `--host` and
trusted by the probe. An expired certificate turns the sensor red with
`certificate-invalid`. Use `--skip-verify` for servers with a self-signed one.

| Code | Meaning |
| --- | --- |
| `resolve-failed`, `refused`, `timeout`, `connection-lost` | no usable connection |
| `no-starttls` | the server does not offer STARTTLS |
| `certificate-invalid`, `tls-failed` | the certificate or the handshake failed |
| `rejected` | the server answered with an SMTP error code, for example to STARTTLS |
