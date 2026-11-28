// Declarative pipeline: each stage calls ci.py, the same script GitHub Actions runs.
// Agent needs Python 3.11+ only (pure-library project).

def ci(String stages) {
  if (isUnix()) { sh "${env.PY} ci.py ${stages}" } else { bat "${env.PY} ci.py ${stages}" }
}

pipeline {
  agent any
  options {
    timestamps()
    timeout(time: 15, unit: 'MINUTES')
    disableConcurrentBuilds()
    buildDiscarder(logRotator(numToKeepStr: '20'))
  }
  stages {
    stage('Setup') {
      steps {
        script {
          env.PY = isUnix() ? '.venv/bin/python' : '.venv\\Scripts\\python.exe'
          if (isUnix()) {
            sh 'python3 -m venv .venv && .venv/bin/python -m pip install -q -e ".[dev]"'
          } else {
            bat 'python -m venv .venv && .venv\\Scripts\\python.exe -m pip install -q -e ".[dev]"'
          }
        }
      }
    }
    stage('Lint + tests') { steps { script { ci('lint unit') } } }
    stage('Benchmark')    { steps { script { ci('bench') } } }
  }
  post {
    always { junit allowEmptyResults: true, testResults: 'reports/*.xml' }
  }
}
