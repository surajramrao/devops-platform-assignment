// Run only from a protected branch. Agents have separate short-lived identities.
pipeline {
  agent none
  options { disableConcurrentBuilds(); timestamps(); skipDefaultCheckout(true) }
  stages {
    stage('Build, scan and sign') {
      agent { label 'eu-image-builder' }
      steps {
        deleteDir()
        checkout scm
        sh 'bash ci/publish.sh'
        stash name: 'release', includes: 'out/release.json,ci/promote.py,ci/metrics.py,deploy/*.py,deploy/fleet.json'
        archiveArtifacts artifacts: 'out/release.json', fingerprint: true
      }
    }
    stage('Dev') {
      agent { label 'eu-dev-release' }
      steps {
        deleteDir()
        unstash 'release'
        sh 'python3 -m ci.promote dev'
      }
    }
    stage('Staging') {
      agent { label 'eu-stage-release' }
      steps {
        deleteDir()
        unstash 'release'
        sh 'python3 -m ci.promote staging'
      }
    }
    stage('Production') {
      input { message 'Review staging evidence, migration compatibility and approved rings'; submitter 'platform-approvers' }
      agent { label 'eu-prod-release' }
      steps {
        deleteDir()
        unstash 'release'
        sh 'python3 -m ci.promote production'
      }
    }
  }
}
