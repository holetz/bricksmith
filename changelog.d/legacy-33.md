`PythonWheel` and `SparkJar` tasks take a `libraries` attribute that adds your own wheel, pip requirement or jar to the
job's serverless environment (`dependencies` and `java_dependencies`), so a task no longer fails at run time for a
missing library. `SparkSubmit` cannot run on serverless compute, so the bundle build now refuses it with
`unsupported_serverless_task`, and a `SparkJar` task needs `environment_version` 4 or later (`unsupported_option`).
