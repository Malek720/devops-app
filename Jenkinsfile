pipeline {
  agent any

  environment {
    DOCKERHUB_USER = 'malek321'
    TAG            = "${env.BUILD_NUMBER}"
    BACKEND_IMAGE  = "${DOCKERHUB_USER}/devops-backend"
    FRONTEND_IMAGE = "${DOCKERHUB_USER}/devops-frontend"
  }

  // GitHub can't reach the VM's private IP, so Jenkins checks for new commits every ~2 minutes
  triggers { pollSCM('H/2 * * * *') }

  options {
    timestamps()
    buildDiscarder(logRotator(numToKeepStr: '10'))
  }

  stages {
    stage('Checkout') {
      steps { checkout scm }
    }

    stage('Build & test backend (Maven)') {
      steps {
        dir('backend') { sh 'mvn -B clean verify' }
      }
      post {
        always { junit allowEmptyResults: true, testResults: 'backend/target/surefire-reports/*.xml' }
      }
    }

    stage('SonarQube analysis') {
      steps {
        dir('backend') {
          withSonarQubeEnv('sonarqube') {
            sh '''mvn -B org.sonarsource.scanner.maven:sonar-maven-plugin:sonar \
                  -Dsonar.projectKey=devops-backend -Dsonar.projectName=devops-backend'''
          }
        }
      }
    }

    stage('Quality Gate') {
      steps {
        timeout(time: 5, unit: 'MINUTES') { waitForQualityGate abortPipeline: true }
      }
    }

    stage('Build Docker images') {
      steps {
        sh 'docker build -t $BACKEND_IMAGE:$TAG  -t $BACKEND_IMAGE:latest  backend'
        sh 'docker build -t $FRONTEND_IMAGE:$TAG -t $FRONTEND_IMAGE:latest frontend'
      }
    }

    stage('Push to Docker Hub') {
      steps {
        withCredentials([usernamePassword(credentialsId: 'dockerhub-creds',
                         usernameVariable: 'DH_USER', passwordVariable: 'DH_TOKEN')]) {
          sh '''
            echo "$DH_TOKEN" | docker login -u "$DH_USER" --password-stdin
            docker push $BACKEND_IMAGE:$TAG  && docker push $BACKEND_IMAGE:latest
            docker push $FRONTEND_IMAGE:$TAG && docker push $FRONTEND_IMAGE:latest
          '''
        }
      }
      post { always { sh 'docker logout || true' } }
    }

    stage('Deploy to Kubernetes (Minikube)') {
      steps {
        sh '''
          sed -i "s|YOUR_DOCKERHUB_USER|$DOCKERHUB_USER|g; s|IMAGE_TAG|$TAG|g" k8s/*.yaml
          kubectl apply -f k8s/namespace.yaml
          kubectl apply -f k8s/
          kubectl -n devops rollout status deployment/mysql    --timeout=180s
          kubectl -n devops rollout status deployment/backend  --timeout=300s
          kubectl -n devops rollout status deployment/frontend --timeout=180s
        '''
      }
    }
  }

  post {
    always { sh 'docker image prune -f || true' }
  }
}
