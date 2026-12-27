{{/*
Expand the name of the chart.
*/}}
{{- define "inframind.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Fully qualified app name. Truncated to 63 characters to comply with Kubernetes DNS naming
specifications (RFC 1123).
*/}}
{{- define "inframind.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Chart label, recomputed per resource.
*/}}
{{- define "inframind.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Common labels — every templated resource gets these.
*/}}
{{- define "inframind.labels" -}}
helm.sh/chart: {{ include "inframind.chart" . }}
{{ include "inframind.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/*
Selector labels — the immutable subset used by selectors and matchers.
*/}}
{{- define "inframind.selectorLabels" -}}
app.kubernetes.io/name: {{ include "inframind.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
The ServiceAccount name. The Roles let their subject read Secrets, so they are never bound to the
namespace's `default` ServiceAccount: every pod that names none runs as that one.
*/}}
{{- define "inframind.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (printf "%s-sa" (include "inframind.fullname" .)) .Values.serviceAccount.name -}}
{{- else -}}
{{- $name := default "default" .Values.serviceAccount.name -}}
{{- if and .Values.rbac.create (eq $name "default") -}}
{{- fail "serviceAccount.create=false with rbac.create=true needs serviceAccount.name (not `default`)" -}}
{{- end -}}
{{- $name -}}
{{- end -}}
{{- end -}}

{{/*
The Secret name the Deployment references for envFrom. Empty value falls back to the chart's
own Secret resource; non-empty uses the operator-provided one.
*/}}
{{- define "inframind.secretName" -}}
{{- if .Values.existingSecret -}}
{{- .Values.existingSecret -}}
{{- else -}}
{{- printf "%s-secrets" (include "inframind.fullname" .) -}}
{{- end -}}
{{- end -}}

{{/*
Refuse a bus without a password: whoever reaches Redis can forge or suppress incidents.
*/}}
{{- define "inframind.checkRedisUrl" -}}
{{- $url := .Values.secretRef.REDIS_URL | default "" -}}
{{- if not (or .Values.allowUnauthenticatedRedis (regexMatch "^rediss?://[^/@]*:[^/@]+@" $url)) -}}
{{- fail "secretRef.REDIS_URL must carry a password (redis://:<password>@<host>:6379/0); allowUnauthenticatedRedis=true overrides this" -}}
{{- end -}}
{{- end -}}

{{/*
The full image reference. Always rendered as `<repository>:<tag>`; Helm is happy with quoted
strings and so is the kubelet.
*/}}
{{- define "inframind.image" -}}
{{- printf "%s:%s" .Values.image.repository .Values.image.tag -}}
{{- end -}}

{{/*
The read-only rule set both the release-namespace Role and every per-namespace Role carry.
D22's change-correlation watcher needs to read the resource kinds below; nothing in InfraMind
writes to the Kubernetes API or execs into a pod (standard 11 section 11.5). A Role that grows
a `create`/`update`/`pods/exec` verb is a bug.

`secrets` is read-only and used solely to observe *that* a Secret changed — the watcher
records the metadata and never the value (standard 14, D9).
*/}}
{{- define "inframind.rbacRules" -}}
- apiGroups: [""]
  resources:
    - pods
    - pods/log
    - events
    - configmaps
    - secrets
    - services
    - endpoints
  verbs: ["get", "list", "watch"]
- apiGroups: ["apps"]
  resources:
    - deployments
    - statefulsets
    - daemonsets
    - replicasets
  verbs: ["get", "list", "watch"]
- apiGroups: ["autoscaling"]
  resources:
    - horizontalpodautoscalers
  verbs: ["get", "list", "watch"]
{{- end -}}

{{/*
The pod-scheduling tail every Deployment ends with. All four are optional, so an unset value
renders nothing rather than an empty block.

Each nested block is indented relative to the key above it, so the caller can `nindent` the
whole helper to whatever column the pod spec sits at without the mapping drifting.
*/}}
{{- define "inframind.podScheduling" -}}
{{- with .Values.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}
