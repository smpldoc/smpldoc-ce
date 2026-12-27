# Watch it in Grafana

See in one look whether smpldoc works, and hear about it when it does not. It works with Grafana Cloud and with your own Grafana. The
numbers go to your account only.

## 1. Turn the numbers on

Set `SMPLDOC_METRICS=on` and restart the container. `/metrics` then holds numbers, part names and codes, and nothing from a document
([OPERATIONS.md](OPERATIONS.md#metrics)).

## 2. Collect them

Run [Grafana Alloy](https://grafana.com/docs/alloy/latest/) or Prometheus where it can reach the container's port, under the job name
`smpldoc`. For Alloy, with your own address and key from Grafana Cloud (**Connections**, **Hosted Prometheus metrics**):

```alloy
prometheus.scrape "smpldoc" {
  targets         = [{"__address__" = "127.0.0.1:8080"}]
  job_name        = "smpldoc"
  scrape_interval = "60s"
  forward_to      = [prometheus.remote_write.cloud.receiver]
}

prometheus.remote_write "cloud" {
  endpoint {
    url = "https://YOUR-PROMETHEUS-HOST/api/prom/push"
    basic_auth {
      username      = "YOUR-ID"
      password_file = "/etc/alloy/grafana-key"
    }
  }
}
```

For Prometheus, see [OPERATIONS.md](OPERATIONS.md#collect-it).

## 3. Add the dashboard

In Grafana: **Dashboards**, **New**, **Import**, and upload
[`deploy/monitoring/smpldoc-dashboard.json`](../deploy/monitoring/smpldoc-dashboard.json). Choose your Prometheus data source.

The top row says **Working** or **Needs repair**, when mail was last collected, and what failed today. Below it, each part over time, then
jobs and problems by code. What to do about a code is in [ERRORS.md](ERRORS.md), and for what is wrong now, in the portal under **System health**.

## 4. Add the alerts

[`deploy/monitoring/smpldoc-rules.yaml`](../deploy/monitoring/smpldoc-rules.yaml) has them ready. Prometheus reads it as a rule file; for
Grafana Cloud, load it with `mimirtool rules load`. Then choose who is told under **Alerting**, **Contact points**. With one alert only, take this one:

```promql
smpldoc_healthy == 0
```

for 10 minutes. It closes by itself when smpldoc works again.

## A container that has stopped

It cannot say so itself. `SmpldocDown` sees it, because the collector asks from outside the container. If the collector runs on the same
machine, that machine can stop with both on it. So also have something elsewhere ask, such as an alert on missing data:

```promql
absent(smpldoc_healthy{job="smpldoc"})
```

Grafana Cloud evaluates this one in the cloud, so it opens when the whole machine is gone.
