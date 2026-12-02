import type { SkillDetail, SkillResearch } from "@agenteschat/client";
import { keys, useAgents, useApi, useSkillAction, useSkillSettings } from "@agenteschat/client";
import { errorText } from "@agenteschat/client/lib/errors";
import { can } from "@agenteschat/client/lib/permissions";
import {
  Alert,
  Button,
  Card,
  CardHeader,
  Chip,
  Field,
  InfoHint,
  Input,
  List,
  Select,
  Switch,
  Textarea,
} from "@agenteschat/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

/**
 * The skill release gate in Configurações → Skills (ADR 0215): its switch, the canary agents, a candidate's promotion
 * on its sheet, and the research agents submitted. Every write here is a person's, signed in; nothing an agent says
 * fills these fields for them.
 */

const canaryKey = (orgId: string) => [...keys.skills(orgId), "canaries"] as const;
const researchKey = (orgId: string) => [...keys.skills(orgId), "research"] as const;

/** The workspace switch, beside "Agents improve skills by themselves". */
export function ReleaseGateSetting() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const settings = useSkillSettings(org.id, can(org, "manage_agents"));
  const action = useSkillAction(org.id);
  if (settings.data?.releaseGate === undefined) return null;
  return (
    <span className="row" style={{ gap: 10, alignItems: "center" }}>
      <Switch
        id="skills-release-gate"
        checked={settings.data.releaseGate}
        disabled={action.isPending}
        onCheckedChange={(on) => action.mutate({ type: "settings", settings: { releaseGate: on } })}
      />
      <span className="ac-hintline">
        <label htmlFor="skills-release-gate">{t("skills.release.gate")}</label>
        <InfoHint name={t("common.about", { label: t("skills.release.gate") })}>
          {t("skills.release.gateHelp")}
        </InfoHint>
      </span>
    </span>
  );
}

/** "Candidate" on a skill's row. */
export function CandidateChip({ release }: { release?: string }) {
  const { t } = useTranslation();
  return release === "candidate" ? <Chip icon="alert">{t("skills.release.candidate")}</Chip> : null;
}

function useCanaries() {
  const api = useApi();
  const { org } = useOrg();
  return useQuery({
    queryKey: canaryKey(org.id),
    queryFn: () => api.skills.canaries?.(org.id) ?? Promise.resolve<string[]>([]),
    enabled: can(org, "manage_agents") && !!api.skills.canaries,
  });
}

/** Which agents are canaries: they alone use candidates before a person promotes them. */
export function CanaryAgents() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const agents = useAgents(org.id);
  const canaries = useCanaries();
  const set = useMutation({
    mutationFn: ({ agentId, on }: { agentId: string; on: boolean }) =>
      api.skills.setCanary?.(org.id, agentId, on) ?? Promise.resolve({ skillCanary: on }),
    onSuccess: () => qc.invalidateQueries({ queryKey: canaryKey(org.id) }),
    onError: (e) => toast.show(errorText(t, e), "error"),
  });
  if (!canaries.data) return null;
  const on = new Set(canaries.data);
  const list = agents.data ?? [];
  const others = list.filter((a) => !on.has(a.id));
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <span className="ac-hintline">
        <span className="small">{t("skills.release.canaries")}</span>
        <InfoHint name={t("common.about", { label: t("skills.release.canaries") })}>
          {t("skills.release.canariesHelp")}
        </InfoHint>
      </span>
      <span className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
        {list
          .filter((a) => on.has(a.id))
          .map((a) => (
            <Button
              key={a.id}
              size="sm"
              icon="close"
              disabled={set.isPending}
              aria-label={t("skills.release.removeCanary", { name: a.name })}
              onClick={() => set.mutate({ agentId: a.id, on: false })}
            >
              {a.name}
            </Button>
          ))}
        {others.length > 0 && (
          <Select
            size="sm"
            value={undefined}
            placeholder={t("skills.release.addCanary")}
            aria-label={t("skills.release.addCanary")}
            disabled={set.isPending}
            onValueChange={(agentId) => set.mutate({ agentId, on: true })}
            options={others.map((a) => ({ value: a.id, label: a.name }))}
          />
        )}
      </span>
    </div>
  );
}

/** A candidate's sheet: what it is, and its promotion with the evidence on record. */
export function ReleasePanel({ skill: s }: { skill: SkillDetail }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const agents = useAgents(org.id);
  const canaries = useCanaries();
  const [reviewer, setReviewer] = useState<string | undefined>();
  const [verdict, setVerdict] = useState("");
  const [ci, setCi] = useState("");
  const [canary, setCanary] = useState<string | undefined>();
  const [result, setResult] = useState("");
  const promote = useMutation({
    mutationFn: () => {
      if (!api.skills.promote || !reviewer || !canary) throw new Error("unavailable");
      return api.skills.promote(org.id, s.id, {
        reviewer: { agentId: reviewer, verdict },
        ci,
        canary: { agentId: canary, result },
      });
    },
    onSuccess: (done) => {
      toast.show(t("skills.release.promoted", { name: done.name, version: done.version }));
      void qc.invalidateQueries({ queryKey: keys.skills(org.id) });
    },
    onError: (e) => toast.show(errorText(t, e), "error"),
  });
  if (s.release !== "candidate" || !can(org, "manage_agents")) return null;
  const list = agents.data ?? [];
  const canaryIds = new Set(canaries.data ?? []);
  const ready = !!reviewer && !!canary && verdict.trim() && ci.trim() && result.trim();
  return (
    <section className="skill-history" aria-label={t("skills.release.candidate")}>
      <Alert>{t("skills.release.candidateText")}</Alert>
      <Field label={t("skills.release.reviewer")}>
        <Select
          value={reviewer}
          onValueChange={setReviewer}
          placeholder={t("skills.release.pickAgent")}
          options={list.map((a) => ({ value: a.id, label: a.name }))}
        />
      </Field>
      <Field label={t("skills.release.verdict")}>
        <Textarea value={verdict} onChange={(e) => setVerdict(e.target.value)} rows={2} maxLength={2000} />
      </Field>
      <Field label={t("skills.release.ci")}>
        <Input value={ci} onChange={(e) => setCi(e.target.value)} maxLength={2000} />
      </Field>
      <Field label={t("skills.release.canary")}>
        <Select
          value={canary}
          onValueChange={setCanary}
          placeholder={t("skills.release.pickAgent")}
          options={list.filter((a) => canaryIds.has(a.id)).map((a) => ({ value: a.id, label: a.name }))}
        />
      </Field>
      <Field label={t("skills.release.canaryResult")}>
        <Textarea value={result} onChange={(e) => setResult(e.target.value)} rows={2} maxLength={2000} />
      </Field>
      <div className="row">
        <Button
          variant="primary"
          disabled={!ready || promote.isPending}
          loading={promote.isPending}
          onClick={() => promote.mutate()}
        >
          {t("skills.release.promote")}
        </Button>
      </div>
    </section>
  );
}

/** Research agents submitted: theirs to release, and released research to make a candidate once reviewed. */
export function ResearchSection() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const research = useQuery({
    queryKey: researchKey(org.id),
    queryFn: () => api.skills.research?.(org.id) ?? Promise.resolve<SkillResearch[]>([]),
    enabled: !!api.skills.research,
  });
  const release = useMutation({
    mutationFn: (id: string) => api.skills.releaseResearch?.(org.id, id) ?? Promise.reject(new Error("unavailable")),
    onSuccess: () => qc.invalidateQueries({ queryKey: researchKey(org.id) }),
    onError: (e) => toast.show(errorText(t, e), "error"),
  });
  const [converting, setConverting] = useState<SkillResearch | null>(null);
  const [markdown, setMarkdown] = useState("");
  const convert = useMutation({
    mutationFn: (r: SkillResearch) =>
      api.skills.convertResearch?.(org.id, r.id, markdown) ?? Promise.reject(new Error("unavailable")),
    onSuccess: (done) => {
      toast.show(t("skills.research.converted", { name: done.skill.name }));
      setConverting(null);
      void qc.invalidateQueries({ queryKey: researchKey(org.id) });
      void qc.invalidateQueries({ queryKey: keys.skills(org.id) });
    },
    onError: (e) => toast.show(errorText(t, e), "error"),
  });
  const rows = research.data ?? [];
  if (rows.length === 0) return null;
  const admin = can(org, "manage_agents");
  return (
    <Card aria-labelledby="sec-skill-research">
      <CardHeader id="sec-skill-research" icon="search" title={t("skills.research.title")} />
      <p className="small muted">{t("skills.research.untrusted")}</p>
      <List aria-label={t("skills.research.title")}>
        {rows.map((r) => (
          <div key={r.id} className="ac-list__row stack" style={{ gap: 6 }}>
            <span className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <strong>{r.title}</strong>
              <Chip>{t(`skills.research.state.${r.state}`)}</Chip>
              {r.review && <span className="small muted">{r.review.notes}</span>}
            </span>
            <ul className="small">
              {r.sources.map((src) => (
                <li key={src.url}>
                  <a href={src.url} target="_blank" rel="noopener noreferrer nofollow">
                    {src.title || src.url}
                  </a>
                </li>
              ))}
            </ul>
            <pre className="small" style={{ whiteSpace: "pre-wrap", maxHeight: 220, overflow: "auto" }}>
              {r.material}
            </pre>
            <span className="row" style={{ gap: 8 }}>
              {r.state === "private" && (
                <Button size="sm" disabled={release.isPending} onClick={() => release.mutate(r.id)}>
                  {t("skills.research.release")}
                </Button>
              )}
              {admin && r.state === "reviewed" && r.review?.verdict === "recommend" && (
                <Button
                  size="sm"
                  onClick={() => {
                    setConverting(r);
                    setMarkdown(r.material);
                  }}
                >
                  {t("skills.research.convert")}
                </Button>
              )}
            </span>
            {converting?.id === r.id && (
              <div className="ac-form">
                <Field label={t("skills.research.markdown")}>
                  <Textarea value={markdown} onChange={(e) => setMarkdown(e.target.value)} rows={10} />
                </Field>
                <span className="row" style={{ gap: 8 }}>
                  <Button onClick={() => setConverting(null)}>{t("common.cancel")}</Button>
                  <Button
                    variant="primary"
                    disabled={!markdown.trim() || convert.isPending}
                    loading={convert.isPending}
                    onClick={() => convert.mutate(r)}
                  >
                    {t("skills.research.convert")}
                  </Button>
                </span>
              </div>
            )}
          </div>
        ))}
      </List>
    </Card>
  );
}
