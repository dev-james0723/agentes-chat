import type { ComputeHubStatus } from "@agenteschat/client";
import { useApi } from "@agenteschat/client";
import { can } from "@agenteschat/client/lib/permissions";
import { Button, Card, CardFooter, CardHeader } from "@agenteschat/ui";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import "./compute-hub.css";

type Provider = ComputeHubStatus["providers"][number];

export function ComputeHubCard() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const method = api.customConnectors.computeHubStatus;
  const allowed = can(org, "manage_connectors") && can(org, "view_usage");
  const enabled = allowed && Boolean(method);
  const query = useQuery({
    queryKey: ["org", org.id, "compute-hub-status"],
    queryFn: () => {
      if (!method) throw new Error("Compute Hub status unavailable");
      return method(org.id);
    },
    enabled,
    staleTime: 15000,
    refetchInterval: 60000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
  });
  if (!enabled) return null;
  return (
    <Card aria-labelledby="sec-compute-hub" aria-busy={query.isFetching}>
      <CardHeader
        id="sec-compute-hub"
        icon="computer"
        title={t("computeHub.title")}
        subtitle={t("computeHub.subtitle")}
        action={
          <Button size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>
            {query.isFetching ? t("common.refreshing") : t("common.reload")}
          </Button>
        }
      />
      {query.isPending && (
        <p className="small muted" role="status">
          {t("common.loading")}
        </p>
      )}
      {query.isError && (
        <p className="small muted" role="alert">
          {t("common.loadFailed")}
        </p>
      )}
      {!query.isError && query.data?.providers.length === 0 && <p className="small muted">{t("computeHub.empty")}</p>}
      {!query.isError &&
        query.data?.providers.map((provider) => <ComputeProvider key={provider.connectionId} provider={provider} />)}
      <CardFooter>{t("computeHub.note")}</CardFooter>
    </Card>
  );
}

function ComputeProvider({ provider: p }: { provider: Provider }) {
  const { t, i18n } = useTranslation();
  const amount = (n: number | undefined) =>
    n === undefined ? "—" : new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 3 }).format(n / 1000);
  const whole = (n: number | undefined) => (n === undefined ? "—" : new Intl.NumberFormat(i18n.language).format(n));
  const state =
    p.state === "balance_verified"
      ? p.dispatchEnabled
        ? p.admissionReady
          ? "ready"
          : "blocked"
        : "readonly"
      : p.state;
  return (
    <section className="compute-provider" aria-label={p.label}>
      <div className="compute-provider__head">
        <strong>{p.label}</strong>
        <span className="compute-provider__state">{t(`computeHub.${state}`)}</span>
      </div>
      {p.state === "balance_verified" && (
        <>
          <dl className="compute-provider__metrics">
            <div>
              <dt>{t("computeHub.balance")}</dt>
              <dd className="compute-provider__balance">
                {amount(p.balanceMcu)} <span>{t("computeHub.unit")}</span>
              </dd>
            </div>
            <div>
              <dt>{t("computeHub.rate")}</dt>
              <dd>
                {amount(p.rateMcu)} {t("computeHub.hourlyUnit")}
              </dd>
            </div>
            <div>
              <dt>{t("computeHub.active")}</dt>
              <dd>{whole(p.activeAssignments)}</dd>
            </div>
            {p.reservedMcu !== undefined && (
              <div>
                <dt>{t("computeHub.reserved")}</dt>
                <dd>
                  {amount(p.reservedMcu)} {t("computeHub.unit")}
                </dd>
              </div>
            )}
            {p.capMcu !== undefined && (
              <div>
                <dt>{t("computeHub.cap")}</dt>
                <dd>
                  {amount(p.capMcu)} {t("computeHub.unit")}
                </dd>
              </div>
            )}
            {p.settlementPendingJobs !== undefined && (
              <div>
                <dt>{t("computeHub.settlement")}</dt>
                <dd>{whole(p.settlementPendingJobs)}</dd>
              </div>
            )}
            {p.unknownJobs !== undefined && (
              <div>
                <dt>{t("computeHub.unknown")}</dt>
                <dd>{whole(p.unknownJobs)}</dd>
              </div>
            )}
          </dl>
          {!!p.jobs?.length && (
            <div className="compute-provider__jobs">
              <h3>{t("computeHub.jobs")}</h3>
              <ul>
                {p.jobs.map((j) => (
                  <li key={j.id}>
                    <span>
                      {j.gpu} · {j.id.slice(0, 8)}
                    </span>
                    <span>
                      {t(`computeHub.job.${j.state}`)} · {amount(j.reservedMcu)} {t("computeHub.unit")}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
      {p.observedAt && (
        <p className="small muted">
          {t("computeHub.observed", { time: new Date(p.observedAt).toLocaleString(i18n.language) })}
        </p>
      )}
    </section>
  );
}
