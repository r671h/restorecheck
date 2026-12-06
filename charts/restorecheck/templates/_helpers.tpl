{{/* Names and labels. */}}
{{- define "restorecheck.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "restorecheck.fullname" -}}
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

{{- define "restorecheck.selectorLabels" -}}
app.kubernetes.io/name: {{ include "restorecheck.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "restorecheck.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "restorecheck.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "restorecheck.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "restorecheck.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "restorecheck.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) -}}
{{- end -}}

{{- define "restorecheck.dbSecretName" -}}
{{- printf "%s-db" (include "restorecheck.fullname" .) -}}
{{- end -}}

{{/*
One target of restorecheck.yaml. The backup is restored into the PostgreSQL sidecar of the pod, in a
database of its own that the external engine creates before and drops after the run.
Argument: the target from the values.
*/}}
{{- define "restorecheck.targetConfig" -}}
{{- $restore := default (dict) .restore -}}
{{- $entry := omit . "postgres" "resources" "restore" -}}
{{- $engine := dict
  "engine" "external"
  "dsn" (printf "postgresql://postgres:${RESTORECHECK_DB_PASSWORD}@127.0.0.1:5432/verify-%s" .name)
  "recreate_database" true
-}}
{{- $_ := set $entry "restore" (merge $engine (pick $restore "timeout" "roles" "no_owner")) -}}
{{- toYaml $entry -}}
{{- end -}}

{{/*
restorecheck.yaml. Arguments: root (the chart context), targets (a list), state (a state file path
or empty).
*/}}
{{- define "restorecheck.config" -}}
{{- $values := .root.Values -}}
version: 1
{{- with $values.defaults }}
defaults:
  {{- toYaml . | nindent 2 }}
{{- end }}
targets:
{{- range .targets }}
  - {{ include "restorecheck.targetConfig" . | indent 4 | trim }}
{{- end }}
{{- with $values.config }}
{{ toYaml . }}
{{- end }}
{{- if and (eq $values.mode "serve") $values.serve.apiTokenSecret.name (not (hasKey $values.config "api")) }}
api:
  enable_trigger: true
  token: ${RESTORECHECK_API_TOKEN}
{{- end }}
{{- with .state }}
state:
  path: {{ . }}
{{- end }}
{{- end -}}

{{/*
The pod: PostgreSQL as a native sidecar (an init container with restartPolicy: Always), so it is ready
before restorecheck starts and stops when restorecheck exits, which lets a Job complete.
Arguments: root, postgres (the merged sidecar settings), resources, args (of restorecheck),
configMap (its name), restartPolicy, probes (for serve), stateFile (empty without state).
*/}}
{{- define "restorecheck.podSpec" -}}
{{- $root := .root -}}
{{- $values := $root.Values -}}
{{- $pg := .postgres -}}
serviceAccountName: {{ include "restorecheck.serviceAccountName" $root }}
# restorecheck needs no access to the Kubernetes API.
automountServiceAccountToken: false
restartPolicy: {{ .restartPolicy }}
enableServiceLinks: false
{{- with $values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
securityContext:
  runAsNonRoot: true
  seccompProfile:
    type: RuntimeDefault
initContainers:
  - name: postgres
    image: {{ $pg.image }}
    imagePullPolicy: IfNotPresent
    restartPolicy: Always
    # Durability is pointless for a database that lives for one run; it only listens on the pod's
    # loopback, so only restorecheck reaches it.
    args:
      - -c
      - listen_addresses=127.0.0.1
      - -c
      - fsync=off
      - -c
      - synchronous_commit=off
      - -c
      - full_page_writes=off
    env:
      - name: POSTGRES_PASSWORD
        valueFrom:
          secretKeyRef:
            name: {{ include "restorecheck.dbSecretName" $root }}
            key: password
      - name: PGDATA
        value: /var/lib/postgresql/data/pgdata
    startupProbe:
      exec:
        # TCP on 127.0.0.1: the temporary server of the image's first start listens on the
        # socket only and must not count as ready.
        command: ["pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"]
      periodSeconds: 2
      failureThreshold: 150
    securityContext:
      runAsUser: {{ $pg.uid }}
      runAsGroup: {{ $pg.uid }}
      runAsNonRoot: true
      readOnlyRootFilesystem: true
      allowPrivilegeEscalation: false
      capabilities:
        drop: ["ALL"]
    resources:
      {{- toYaml $pg.resources | nindent 6 }}
    volumeMounts:
      - name: postgres-data
        mountPath: /var/lib/postgresql/data
      - name: postgres-run
        mountPath: /var/run/postgresql
      - name: postgres-tmp
        mountPath: /tmp
      - name: shm
        mountPath: /dev/shm
containers:
  - name: restorecheck
    image: {{ include "restorecheck.image" $root }}
    imagePullPolicy: {{ $values.image.pullPolicy }}
    args:
      {{- toYaml .args | nindent 6 }}
    env:
      - name: RESTORECHECK_DB_PASSWORD
        valueFrom:
          secretKeyRef:
            name: {{ include "restorecheck.dbSecretName" $root }}
            key: password
      - name: RESTORECHECK_LOG_FORMAT
        value: json
      {{- if and (eq $values.mode "serve") $values.timeZone }}
      - name: TZ
        value: {{ $values.timeZone | quote }}
      {{- end }}
      {{- if and (eq $values.mode "serve") $values.serve.apiTokenSecret.name }}
      - name: RESTORECHECK_API_TOKEN
        valueFrom:
          secretKeyRef:
            name: {{ $values.serve.apiTokenSecret.name }}
            key: {{ $values.serve.apiTokenSecret.key }}
      {{- end }}
      {{- with $values.env }}
      {{- toYaml . | nindent 6 }}
      {{- end }}
    {{- with $values.envFrom }}
    envFrom:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    {{- with .probes }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
    securityContext:
      runAsUser: 10001
      runAsGroup: 10001
      runAsNonRoot: true
      readOnlyRootFilesystem: true
      allowPrivilegeEscalation: false
      capabilities:
        drop: ["ALL"]
    resources:
      {{- toYaml .resources | nindent 6 }}
    volumeMounts:
      - name: config
        mountPath: /etc/restorecheck
        readOnly: true
      - name: work
        mountPath: /tmp
      {{- if $values.state.existingClaim }}
      - name: state
        mountPath: /var/lib/restorecheck
      {{- end }}
volumes:
  - name: config
    configMap:
      name: {{ .configMap }}
  - name: work
    emptyDir:
      sizeLimit: {{ $values.workDirSizeLimit }}
  - name: postgres-data
    emptyDir:
      {{- if $pg.dataInMemory }}
      medium: Memory
      {{- end }}
      sizeLimit: {{ $pg.dataSizeLimit }}
  - name: postgres-run
    emptyDir:
      sizeLimit: 16Mi
  - name: postgres-tmp
    emptyDir:
      sizeLimit: 1Gi
  - name: shm
    emptyDir:
      medium: Memory
      sizeLimit: {{ $pg.shmSizeLimit }}
  {{- if $values.state.existingClaim }}
  - name: state
    persistentVolumeClaim:
      claimName: {{ $values.state.existingClaim }}
  {{- end }}
{{- with $values.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $values.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $values.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* Seconds in a restorecheck duration such as 30m, 1h30m or 90s. */}}
{{- define "restorecheck.seconds" -}}
{{- $total := 0 -}}
{{- range $part := regexFindAll "[0-9]+[dhms]" (toString .) -1 -}}
{{- $number := trimSuffix "d" (trimSuffix "h" (trimSuffix "m" (trimSuffix "s" $part))) | int -}}
{{- $unit := regexFind "[dhms]$" $part -}}
{{- $factor := get (dict "d" 86400 "h" 3600 "m" 60 "s" 1) $unit -}}
{{- $total = add $total (mul $number $factor) -}}
{{- end -}}
{{- $total -}}
{{- end -}}
