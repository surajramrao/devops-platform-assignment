// One job per stack on a regional read-only agent with state lock permissions.
pipeline {
  agent { label 'eu-drift-reader' }
  triggers { cron('H H(1-4) * * *') }
  options { disableConcurrentBuilds(); timeout(time: 30, unit: 'MINUTES') }
  stages {
    stage('Compare AWS resources to saved state') {
      steps {
        script {
          def rc = sh(script: 'bash infra/plan.sh drift', returnStatus: true)
          if (rc == 2) { unstable('Drift detected. Review changes before reconciliation.') }
          else if (rc != 0) { error('Unable to complete the regional drift check') }
        }
      }
    }
  }
  post { always { deleteDir() } }
}
