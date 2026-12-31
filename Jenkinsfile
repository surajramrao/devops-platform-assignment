// Run only from a protected branch. Agents have separate short-lived identities.
pipeline {
  agent none
  options { disableConcurrentBuilds(); timestamps(); skipDefaultCheckout(true) }
  stages {
    stage('Build once or accept supplied images') {
      agent { label 'eu-image-builder' }
      steps {
        deleteDir()
        checkout scm
        sh 'bash ci/publish.sh'
        stash name: 'release', includes: 'out/release.json'
        archiveArtifacts artifacts: 'out/release.json', fingerprint: true
      }
    }
    stage('Verify, scan and sign') {
      agent { label 'eu-image-signer' }
      steps {
        deleteDir()
        checkout scm
        unstash 'release'
        sh 'bash ci/sign.sh'
      }
    }
    stage('Dev') {
      agent { label 'eu-dev-release' }
      steps {
        deleteDir()
        checkout scm
        unstash 'release'
        sh 'python3 -m ci.promote dev'
      }
    }
    stage('Staging') {
      agent { label 'eu-stage-release' }
      steps {
        deleteDir()
        checkout scm
        unstash 'release'
        sh 'python3 -m ci.promote staging'
      }
    }
    stage('Production') {
      input { message 'Review staging evidence, migration compatibility and approved rings'; submitter 'platform-approvers' }
      agent { label 'eu-prod-release' }
      steps {
        deleteDir()
        checkout scm
        unstash 'release'
        sh 'python3 -m ci.promote production'
      }
    }
  }
}
